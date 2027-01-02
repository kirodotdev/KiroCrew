# Subagent Module

<!-- docs-lint: wrong-on-purpose auto_approve_spawn -->

## Overview

The subagent module (`kiro_crew/subagent.py`) spawns isolated background agents for parallel task execution. Each subagent gets its own LLM session via `SessionManager`, runs a focused task, and announces the result via callback.

Supports `on_tool_approval` callback for interactive tool approval (routed through gateway's approval system in Normal/Trust modes).

See also: [context management § 3](../../architecture/context-management.md#3-sub-agent-sessions-spawn_run), which restates what a child session's context carries.

Subagent admission captures a frozen `ExecutionContext` before queueing,
approval or provider allocation. An ordinary child inherits its parent's member
and store. A parent session with no execution record yet (a channel conversation
whose first turn is not saved) hands down its live selection
(`SessionManager.get_agent_selection`) instead:
`execution_context.recordless_parent_execution` builds that child's execution for
both `resolve_spawn_execution` and `/api/spawn`, so the child runs the parent's
agent, and an unusable selection is refused rather than run as `kirocrew`. Only a
request with no parent, or a parent on the default template, gets `kirocrew`.
Explicit `target_member` (and Crew dispatch's member selector) resolves
an existing target under the ordinary spawn, owner/app and governance checks.
An `agent` override changes the execution template only; a project or template
name never selects memory. The queued task parameters carry the serialized
snapshot, so restarting or draining the queue never re-resolves a replacement
parent or current member display label.
Async spawn and cold continuation read missing canonical records off-loop once.
Session-map, busy, retention and policy mutations stay on-loop, with busy/admission
rechecked after the read. Retry carries the original run's member, app and mode
even after its parent closes; it never reconstructs them from the current parent.

Incognito and temporary spawns retain queued work only in memory. They always
keep their queue entry, including when the durable dispatch window is full, and
refill never evicts that sole copy. Only persistent entries consume the durable
window budget; the shared running cap, stagger, child reserve and memory floor
still apply. A restricted start that does not fit the floor waits in that
in-memory window instead of a store deferral: its entry carries
`MEMORY_WAIT_UNTIL_KEY` (monotonic, `now + admit_wait_secs`), the pump's pick
skips it until then, and a timer re-pumps when it passes
(`arm_memory_wait`), unless a memory wake clears the stamp sooner (*Memory
waits: event wake and the per-lane share*). That timer is armed one clock tick past the stamp, and a
wake that still finds the stamp ahead re-arms instead of draining: asyncio may
run a handle up to its clock resolution early (15.6 ms on Windows), and a pass
that skipped the entry would arm nothing. A restricted start never claims a
nonexistent row. Cancellation
removes its in-memory entry; a process restart cannot replay it. Restricted
admission diagnostics retain identifiers and lifecycle outcomes, not task text
or callback exception bodies.

`create_agent_folder` writes the canonical `execution_context` inside the run's
ordinary `state.json`. This record also owns selected template, stable member ID,
store ID, privacy mode and app attribution. New runs create no `memory.json` or
`agent.json` grant registry and no private/public body copy. Continuation reads
this owner record, retains its member/store after the original parent closes,
and fails on unknown or malformed member identity rather than choosing Global.
Existing V1 run records remain readable; old V2 formats are not migrated. The
pre-canonical writer marked Global and named V1 runs with `memory_binding_version=2`
as well: those runs read their existing `member-memory-bindings/<id>/memory.json`
only to retain the matching V1 store, original app owner and retention mode. A
missing, redirected or malformed sidecar refuses continuation. This is an existing
V1 consumer dependency, not V2 compatibility or a new registry writer; neither
the sidecar nor real memory data is migrated or repaired. Follow-up runs use the
canonical execution record.
Run execution publication and continuation read/owner-check/publication run in
one worker block using the captured context. Cancellation drains publication
before cleanup; filesystem locks and durable writes do not block the gateway loop.
The selection namespace describes persona selection independently of memory:
an explicitly selected template can inherit its parent's member/store. A one-turn
template override does not rewrite continuation lineage. A new continuation may
refresh ordinary member persona/capability configuration before dispatch, while
retaining the original member/store from the captured owner record.

The run's mode can only retain or tighten its original restriction. Incognito
and Temporary runs have live state and suppress persisted task, result and
transcript bodies; Incognito may recall memory, Temporary cannot. Neither can
write learned memory. Transient run state is discarded once terminal writers
settle; a retained conversation keeps only its original run state until release
or the existing conversation TTL. The canonical app owner remains separate from memory
routing: an absent or invalid app field in a new record is not a person-owned
run. Explicit template selection cannot remove app scope or bypass governance.

The ordinary `messaging.identity.publish_turn_identity` still publishes strict
transport/session identity before each dedicated attempt. Shared runtime handles
carry their own session key and ordinary token; member confidentiality proof and
PID ancestry publication are removed. Shared runtime ownership, unreaped handle
recognition, cleanup identities, spawn approval and callback delivery remain
unchanged. Member capability and native prompt documents still require a runtime
prepared for that member before launch.

Prompt construction receives the captured context explicitly and reads permanent
rules/brief/profile documents directly. Learned database preparation is optional
for this prompt; an explicit learned-memory operation fails on unavailable or
wrong-store data without selecting Global. Provider privacy mode is supplied
before shared-session creation or dedicated startup. `run_turn.py` keeps the
builder's prompt segments when adding its hook prefix through `prepend_injected`:
only the prefix is injected, and an empty prefix leaves the prompt unchanged.
Initial sends and zero-activity resends reuse that same segmented prompt, so
memory and hook image paths stay text while the task's own images can attach.

Continuation tools retain the original `subagent:<conversation-id>` while each
follow-up has its own run ID. A request naming a running follow-up's ID checks
its owner's conversation for activity and is refused as `conversation_busy`. A
request naming a finished follow-up's ID continues under `subagent:<that-id>`.
Ordinary HTTP caller recognition uses the unique
active continuation for that conversation; queued or completed runs cannot supply
a live caller. The frozen record supplies memory and app scope independently of
that liveness check.

Every backend records the provider's actual working directory alongside its
session id. The next continuation uses this directory even when its target is
itself a completed follow-up and the gateway has restarted. This uses the common
provider `cwd` property, falling back to the admitted directory when unavailable;
the legacy Claude client fallback remains for providers without that property.
That record (`session_id` + `cwd` in `state.json`) is written once, after session
acquisition, with one bounded retry on an exception or a skipped merge, the same
as the pre-spawn model-provenance write; a record that still fails to land is
logged at WARNING rather than debug, so a continuation that loses its project is
visible in the log. Persistence never blocks the run.
When the recorded directory resolves to the current pool default, continuation
omits the redundant override. Disabled overrides therefore do not reject a turn
that stays in the default directory. A different recorded directory remains an
explicit override and must pass current directory policy, including after the
pool default changes. A recorded directory that no longer exists is forwarded
anyway, so `spawn` refuses it, with one exception: the run's own per-run scratch
directory (`workspace_root()/<its session key>`, recorded only by a run spawned
without a cwd and reclaimed when that run ends) is omitted, so the follow-up
goes where a spawn without a cwd goes (`recorded_cwd_impl`). While that scratch
directory is still on disk (the gateway stopped with the run in flight, or the
run left a file in it) it is forwarded like any other directory, and the spawn
gate admits it although no allowed root holds the workspace, also when
`agent.subagent_cwd_allowed_roots` is `[]` or cannot be read: a continuation's
`cwd` that resolves to exactly `<resolved workspace root>/<the directory name
derived from its conversation key>` and is a directory passes
(`session_work_dir.conversation_run_dir`), and the run starts in that resolved
path. The directory is derived from the key, never from the path handed in, so a
link at that name, a path that climbs out with `..`, a directory inside it, a
neighbour sharing its prefix, another conversation's directory and a spawn that
is not a continuation are refused by the allowlist as before.

A run whose parent session is bound to a remote session environment inherits it
before its session starts (`coder.session_launch.inherit_environment_for_subagent`):
the child works in the parent's remote workspace behind the same tool fence, and
always takes the dedicated-process arm, because neither a shared runtime nor the
companion runtime can host a fenced remote session for it. When the inherited
choice cannot be read or written the run fails; it never falls back to the
gateway machine. Contract detail: [providers](providers.md).

A child also inherits the memory its parent's chat is frozen to
(`memory_provider.resolver.inherit_snapshot`, run before its first context build): a
switch after the parent started never sends the child's reads or writes to another
provider. A child already frozen keeps its own choice. A child with no session record
gets one holding only that choice (`sessions/subagent_<id>.jsonl`), and it leaves with
the run folder: both removal sites (`prune_stale_tombstones`, `delete_agent_folder`)
call `resolver.forget_inherited_snapshot`, which deletes the record while it is one
metadata line holding nothing but the inherited choice, and keeps it otherwise. A
delete the platform refused is tried again (`session_line_delete.delete_own_metadata_line`),
because no later sweep finds the record once its folder is gone. Its
`.jsonl.lock` sentinel is then the sessions janitor's (`session_staging_sweep`).
Nothing else removes it, and the session listing reads every record in the folder.
Pinned by `test_subagent_session_record_reclaim.py`. Detail:
[memory-skills-hooks](memory-skills-hooks.md), "Memory providers".

## Parent execution activity

`SubagentManager.has_current_execution_for(parent_session_key)` is the loop-safe,
in-memory execution predicate for session activity. It includes unfinished run
records except parked spawn approvals, live outer run tasks, live follow-up watchers
and unfinished owned terminal reports. Each actual `_run` outer asyncio task
registers its `(run id, parent)` ownership after the approval wait, and a task
completion callback removes it. Task-keyed ownership survives completed-record
eviction and removal from the run-id task index, covering both the inner
done-to-report gap and remote or late cleanup after report settlement; overlapping
attempts of the same run id retain independent owners. The report and watcher
ownership maps also survive completed-record eviction. Completed tasks do not
count even while their done callbacks have not removed them. Queue entries alone
are not execution: `published_queued_depths()` supplies the independent queued
activity from the producer's latest published frame. Neither probe reads the store.
The synthesis arm's `has_in_memory_pending_work_for` retains its own broader terms;
it is not a queued-only predicate.

## Composition

`kiro_crew/subagent.py` is the facade and the one namespace of the subagent family:
`kiro_crew.subagent.<name>` is the import path and the patch target for everything
below, and every function the family defines runs on that module's globals.

| Module | Owns |
|---|---|
| `subagent.py` | The import block (including the agent-sdk boundary edges baselined for this file), the logger, the `ClaudeCodeProvider` sentinel, the background-task registry, the re-exports and the composition tail |
| `subagent_parts/run_limits.py` | The timeouts, limits and wire markers a run is held to (the Constants below) |
| `subagent_parts/run_output.py` | What a run reports: redaction and truncation, exception text, the done result, the usage line, `SubagentDelivery`, `_RunCreditAccounting` |
| `subagent_parts/agent_policy.py` | Which agent a spawn may name: the refusal codes, app ownership, governance vetting, parent spawn policy, `validate_cwd` |
| `subagent_parts/spawn_allowlists.py` | The reserved names, `visible_agent_names` (the one filter every roster passes through), and the parent spec's `availableAgents` allowlists at each scope: reading, memo, glob match, the unreadable-spec wording. Also runs before the facade is loaded (below) |
| `subagent_parts/model_choice.py` | Which model and reasoning effort a run uses, and the effort notes |
| `subagent_parts/host_memory.py` | Host and cgroup memory readings, the memory guard's out-of-view stall reading (`out_of_view_memory_stall_us`), process-subtree sampling, the count ceiling and `resolve_max_subagents`. Also runs before the facade is loaded (below) |
| `subagent_parts/start_pricing.py` | What a start costs in memory, the admitted-start reserve, the one off-loop host reading |
| `subagent_parts/run_record.py` | The run record, `SubagentInfo`, and the scope fields it carries |
| `subagent_parts/delivery.py` | How a run's outcome reaches its parent: the callback contracts, the delivery-routing field table and `delivery_is_parked`, the teardown gate's run ids |
| `subagent_parts/manager.py` | `SubagentManager`: its constructor, class attributes and properties, the durable task queue it opens and closes, and one binding per other method |
| `subagent_parts/config_surface.py` | The manager's live configuration: sizing re-reads, the turn limit, the completion keep, the effective cap and its raise listener, the queue dispatch release |
| `subagent_parts/admission_surface.py` | The spawn entry: admission (sync and async) and its spawn approval, the startup population and its clock, the run-id draw, the memory-pressure hold, the queue drain and dispatch, the queued-run and task-memory reads |
| `subagent_parts/continuation_surface.py` | Continuable conversations: successor claims, `continue_conversation`, steering and follow-ups, conversation release and the registry rebuild |
| `subagent_parts/monitor_surface.py` | The orphan and stall watch: the reaper loop, process probes and orphan notices, stall attribution and slow-command notes, live cost sampling, the dependency coordinator, the task-queue pump |
| `subagent_parts/terminal_surface.py` | Terminal reports: the finalize claim and the report's await, the slot release, forced reaps and session kills, the tombstone writer, panel-dismissal settling, the injection-failure notice, the wave and batch digest |
| `subagent_parts/run_surface.py` | The run loop glue: `_run`, `_run_inner`, the stop-recovery and dependency yields, shared-session recognition and the sharing plan, the provider seam, run lookups, the queue-depth and pending-work queries, the off-loop state and result writers |
| `subagent_parts/cancellation_surface.py` | Cancellation: the one intentional-cancel chokepoint, queued-run stops, cancel recovery, the parent-end teardown wrappers and their fence |
| `subagent_restart_resume.py` | The record of the runs a restart cut, the next start's take of it, the per-conversation resume cap, and the resume the orphan reconciliation tries before its notice |
| `subagent_crash_resume.py` | After a proven unclean exit: the crash resume set built from the orphans, the Resume hold on their chats, and the hand-off of the noticed parents to the wake |
| `subagent_manager/` | The coordinators `SubagentManager` delegates to (`OrphanStallMonitor`, `TerminalCoordinator`, `SpawnAdmissionCoordinator`, `ContinuationCoordinator`, `WaveDigestCoordinator`, `RunEventCoordinator`, `CancellationCoordinator`) |

**One namespace, two rebinding passes.** The shared `kiro_crew._facade_compose.compose`
(called with `host=SubagentManager`) rebinds every function a `subagent_parts` owner
defines (and the methods of its classes) onto `subagent.py`'s globals; `subagent_manager.bind_component_globals` does the same for the coordinators'
`*_impl` methods, which are disjoint objects. A `patch("kiro_crew.subagent.<name>")`
therefore reaches every reader wherever its code lives. A value an owner computes while it
is imported -- a constant, a default argument, a class body, a dataclass field factory --
reads the owner's own globals, as the one-module file read them once at import; so does
`typing.get_type_hints` on an owner's class (`SubagentDelivery` resolves; `_RunCreditAccounting.info`
names `SubagentInfo`, which `run_output` binds for type checking only). Pinned by
`test/test_subagent_parts_composition_contract.py` (bytecode sweep, patch reach derived
from the test trees, import graph, the moved names' BASE shapes, the class inventory).

**Two owners also run before the facade is loaded.** A stdio tool server names the
sub-agent ceiling and the agents the calling parent may spawn in a tool description it
writes before it loads its handlers, and loading `kiro_crew.subagent` is most of what
loading the handlers costs (mcp.md, "A server lists its tools before it loads its
handlers"). So `host_memory` and `spawn_allowlists` import for real every name their
functions read, from the module that defines each, and bind the facade's logger by name.
Until the facade composes them their functions run on their own globals; afterwards on the
facade's, like every owner's, so a patch of `kiro_crew.subagent.<name>` reaches them as
soon as the facade exists. `kiro_crew.subagent_standalone` is the one module besides the
facade that imports them. `compose` replaces an owner's functions when the facade loads,
so a module that bound one earlier would hold the replaced object; `subagent_standalone`
calls the owner's binding as it is at the time of each call, and nothing binds an owner
function early. Pinned by `test/test_subagent_standalone.py` (every global bound in the
owner, the answers with the facade unloaded, the patch reach after it loads) and by the
importer check in the composition contract.

**The tool server's spawn and headroom tools read through it too.** `resource_status`,
its agent-slice ceiling, and the `spawn_*` tools run in `kirocrew-core`, which never runs
a sub-agent, so they read the host-memory, start-price, usage-line and refusal-code names
from `subagent_standalone` rather than the facade, and the core server never loads the
manager for them. Those readers call `kiro_crew.subagent`'s binding once it is loaded (where
tests patch it), else the owner's. They import `start_pricing`, `run_output` and
`agent_policy` on first use, so the listing path loads no more owners; only the functions
named in `subagent_standalone.STANDALONE_READS` run on those owners' own globals. Pinned by
`test/test_spawn_tools_without_manager.py` (the probe checks the facade stays unloaded after
each tool and the replies carry the usage line, refusal code and each posture; in-process
tests check that a facade patch reaches each reader).

**The class binds its methods.** A `*_surface` owner holds `SubagentManager` methods as
module functions taking the manager as `self`, and `manager.py` binds each one as the class
attribute of the same name (`spawn = _admission_surface.spawn`, `staticmethod(...)` for a
static one), grouped under one comment per surface. The class attribute IS that function,
so `MagicMock(spec=SubagentManager)`, autospec, `inspect.signature` and
`SubagentManager.<name>` patches see what the one-module class had; `compose` gives each
bound function its `SubagentManager.<name>` qualname back. A method that needs the class
body (zero-argument `super()`, `__class__`, a name-mangled attribute) stays in `manager.py`.
Each surface's docstring lists the manager fields it reads and writes. The fields mypy
reports `[has-type]` for when a `*_surface` owner or a `subagent_manager` coordinator reads
them are declared with their types in the class body
(`_admission: SpawnAdmissionCoordinator`): both import the class only under
`TYPE_CHECKING`, so mypy checks them before it infers those fields from `__init__`. A moved
class reports its owner module as its `__module__` (`SubagentManager`, `SubagentInfo`, the
callback Protocols, `_AgingIdSet`, `_BareStateView`), because nothing reads it;
`SpawnApprovalUnreachable` reports `kiro_crew.subagent`, because a traceback, a log line
and a pickle name an exception by its module.

**Where new code goes.** A module-level helper goes in the `subagent_parts` owner of its
responsibility, and `subagent.py` re-exports it; a new `SubagentManager` method goes in the
surface of its responsibility and gets its binding in `manager.py`. Nothing but
`kiro_crew.subagent` imports a module of `subagent_parts` at runtime, except `manager.py`,
which imports the `*_surface` modules its class binds and `run_limits` for its default
arguments; everything else imports the name from `kiro_crew.subagent`. An owner imports
the facade only under `TYPE_CHECKING`, and imports for real only what its own import-time
code needs.

**What stays in `subagent.py`, and why.** The `kiro_crew.acp` / `kiro_crew.providers`
imports (`scripts/check_agent_sdk_boundary.py` lets no other module carry them; owners reach
ACP values through `kiro_crew.agent_sdk.drivers`), the `kiro_crew.subagent` logger the
caplog pins name, and the names the coordinators read from its globals
(`_COMPONENT_GLOBAL_BINDINGS`; the owners' reads are `_PARTS_GLOBAL_BINDINGS`).
## Constants

The subagent constants below are defined in `subagent_parts/run_limits.py` (the
start-pricing ones in `subagent_parts/start_pricing.py`; a row naming another module says
so) and re-exported by `kiro_crew.subagent`, which stays the place to read and patch them.

| Constant | Value | Purpose |
|----------|-------|---------|
| `_MAX_CONCURRENT` | 3 | The `SubagentManager` constructor's `max_concurrent` default. The resolved cap's fallback and floor is `_LEGACY_DEFAULT_MAX` (also 3), and a pinned cap's floor is `config.sections.MAX_SUBAGENTS_FIXED_FLOOR` (3). `agent.max_subagents` defaults to `0` = auto: the cap is `agent.subagent_auto_max` (default 64; where chats do not share an engine, a stored 3 to 63 applies and 64 or more gives 32; a KAS gateway whose engine cannot share keeps 64), a fixed runaway bound standing in for provider concurrency and fd / PID limits; memory bounds starts beneath it through the agent budget (and, where chats do not share, the spawn floor, *Memory guard*), never the count. 3 applies when host memory cannot be read. A positive value pins a fixed cap (floored at 3). The cap is re-derived on every config reload, not only at boot — see [`reconfigure`](#reconfigurecfg--apply_limitscfg--max_concurrentnone--live-config). |
| `_TIMEOUT_SECS` | 0 | The run deadline when `agent.subagent_timeout_secs` is 0 or config is unavailable, from `constants.DEFAULT_SUBAGENT_TIMEOUT_SECS`: 0 is **no deadline**, and a positive value is the operator's own deadline. Each run captures its deadline on `SubagentInfo.timeout_secs` when execution first starts and marks it captured (`_deadline_captured`), so a captured 0 stays no deadline across a recovery's second start and in the reaper and follow-up watcher, and only a run that has not captured yet reads the live default in the reaper. The follow-up watcher starts its expiry clock only once the run has captured (the mark, or a nonzero deadline), whatever the default is, so a deadline set while the run waited for approval is timed from the run's start; with a positive value `asyncio.timeout` and the reaper both enforce it, and the reaper measures it from `_exec_started` while the run executes, so a spawn-approval wait before the first start never spends it (see *Reaper Loop* for a run that is not executing). With 0, `asyncio.timeout(None)` bounds nothing, the reaper skips the deadline check, and the follow-up watcher waits for the run for as long as it lives. A config reload changes the deadline of future runs only. The run also resolves one explicit ACP prompt budget at execution start, never below the live configured transport budget (and, with a positive deadline, at least 60 s past it), and reuses it for every original, retry, fallback, and recovery prompt on the shared and dedicated ACP providers (both declare `prompt_timeout_for_deadline`; an undeclared legacy provider keeps its one-argument `stream(message)` call), so a config cut cannot shorten the transport under an in-flight run. With a positive deadline one prompt is bounded by that transport budget (`agent.chat_turn_timeout_secs`, with a 4-hour floor, or the deadline plus its margin when longer). With no deadline the run passes `limit_bail.NO_DEADLINE_SECS` (a year) as its deadline, so no prompt is cut by the transport either: a wedged prompt is surfaced by the stall flag and, outside a tool call, the health notice, and ended by the tool-stall watchdog (a hung tool call), the parent, the user or the credit budget; `constants.SUBAGENT_TIMEOUT_SECS` (10800) survives only as that floor and as the base of the MCP gateway's hard-wedge ceiling. |
| `DEFAULT_SPAWN_MIN_MEMORY_GB` | 2.0 | Default of `agent.spawn_min_memory_gb`, from `constants.DEFAULT_SPAWN_MIN_MEMORY_GB`: GiB that must remain available AFTER an admitted start. The one source for the dataclass default, the loader fallback, the gate's fallback and `check_memory_available`'s default |
| `_UNLEARNED_DEDICATED_START_GB` | 1.0 | Dedicated start price for a cost bucket with no learned settled figure yet: the default `kirocrew` agent's measured first-session tree (kiro-cli 2.26.1, USS, its MCP roster included), rounded up. See *Memory guard* |
| `_SETTLED_PROJECTION_CEILING_GB` | 2.0 | The most a learned settled figure may raise a dedicated start's price |
| `_SETTLE_AFTER_SECS` | 120 | A row whose own session answered this long ago counts as settled where no sweep can measure it (macOS) |
| `_SHARED_START_SAVING_GB` | 0.35 | What a start that shares its parent's runtime does not launch (the kiro-cli process and its first-session warm-up, measured); a shared start is priced at the dedicated projection less this, never below `_SHARED_START_MIN_GB` (0.05). On a KAS parent, with the runtime fabric on, it is priced at one more session on a live engine instead, `agent_budget.SESSION_COST_MB`, the agent budget's own figure; with it off, main's price. See *Memory guard* |
| `_RSS_SAMPLES_TO_SETTLE` | 2 | Sweeps before a dedicated worker counts as settled and owes nothing (on macOS settled dedicated runtimes and shared sessions keep owing their own prices; see *What each outstanding start owes*) |
| `_DEDICATED_TOPUP_WAIT_SECS` | 60 | Longest a start admitted at the shared price waits for the floor before launching a dedicated process anyway (polls every `_DEDICATED_TOPUP_POLL_SECS`, 2 s) |
| `_ON_DONE_TIMEOUT` | 1200 | Outer cap (`subagent._ON_DONE_TIMEOUT`): max total seconds for semaphore wait + injection (20 minutes), enforced by `asyncio.wait_for` around `_on_done` in `subagent_manager/terminal.py`. Inside it, a channel or no-tab parent gets up to `_MAX_INJECT_ATTEMPTS` (2, `slack/gateway_runtime/subagent_injection.py`) injection attempts, the second only after a timeout, before the failure is queued. On expiry the parent session is reset unless a turn holds its lease (`sessions.turn_holder`): the cancelled route has released its own claim by then, so a turn still holding it is the parent's own, which keeps running. A permit that release handed to a queued delivery names no holder until that delivery runs, so the reset still clears the stuck provider for it |
| `INJECTION_TIMEOUT` | 900 | Inner cap: max seconds for a single `stream_and_collect` call (15 minutes); default `_DEFAULT_INJECTION_TIMEOUT = 900.0`, tunable via `KIROCREW_INJECTION_TIMEOUT` (float seconds, clamped to `_ON_DONE_TIMEOUT`) |
| `_RESET_TIMEOUT` | 30 | Max seconds for session reset in finally block |
| `_TURN_LIMIT` | 0 | Default tool-call limit per subagent, from `constants.DEFAULT_SUBAGENT_MAX_TURNS`: 0 is **no limit** (no config setting; per-spawn via `max_turns`, and an embedder may pass `SubagentManager(default_turn_limit=...)`) |
| `_MAX_CREDITS` | 5000.0 | Credits one run may spend before it is stopped, from `constants.DEFAULT_SUBAGENT_MAX_CREDITS` (configurable via `agent.subagent_max_credits`; 0 is off). Checked at the run's own permission requests, and for calls the engine runs itself (they raise no request to refuse) at a terminal tool result once no dispatched call is still in flight, so every dispatched call has its audit row and its Pre and Post hooks before the run ends (`limit_bail.end_if_spent`). Both read against the live credits of the prompt in flight (`_RunCreditAccounting.live_credits`) through `limit_bail.limit_reached`, and against the settled credits through `limit_bail.over_budget` before every prompt (a Stop-hook continuation, a refusal resume, a recovery nudge, a retry, and the first prompt of a recovery that starts the same record again with the credits its first attempt spent) and before each wait that follows a settled prompt: the withheld terminal's stop-recovery or infrastructure-retry wait, and a failed prompt's usage-limit park or retry backoff (every `usage.settle` in the run's stream is followed by this check before the run waits or sends). A prompt that ended well is checked once more, on its live credits, before the run waits for its own background jobs (`turn_support.jobs_wait`): a run over its budget waits for none, its jobs are stopped and its result says the run reached its credit budget; that wait reads a turn limit or a deadline of 0 as no limit. It cancels nothing because no prompt is in flight, and keeps this attempt's text or what an earlier attempt streamed as the partial. No limit ending replaces an ending that is already owned (`limit_bail.ending_owned`: the run is done, an error is already stamped (a failed child under `on_child_failure=fail_parent`, an expired wait), or a Stop, a parent end or a reap has begun and its teardown has not cancelled the run task yet). `limit_bail.mark_limit_ended` is the one writer of a turn-limit, credit-budget or child-escalation ending and records nothing then; the limit is not named as a request's refusal reason either (`limit_reached` answers none), so the stop's ending stands and no limit failure is counted. It ends as the turn limit does: bail reason `credit_limit`, `error = "credit_limit:<n>"`, partial result kept, and `spawn_continue` resumes it. A harness that bills no credits never reaches it. The checks read what the provider has reported: `live_credits` sees a prompt's spend while it runs only where the transport reports it then; the KAS session handle sets a prompt's credits from its `turn_completion` frame (`session_handle_kas._apply_kas_turn_completion`), so on KAS the per-call checks see earlier prompts only, the budget is enforced at the next prompt boundary, a prompt that crosses it runs to its end, and one that ends normally is the run's result. |
| `_STALL_IDLE_SECS` | 120 | Seconds with no stream activity before a running subagent is surfaced as **stalled** in the running-card (configurable via `agent.subagent_stall_idle_secs`). The badge never terminates anything. Its one effect beyond the card: a stalled child no longer holds the parent's user messages (`chat_turn.queue_drain.subagents_hold_user_messages`): a new send is dispatched, and a message already parked when the flag is set drains immediately — the `subagent_stalled` event fires `chat_turn.queue_drain.drain_idle_parent_queue_for_stall`, which starts the idle parent slot's queued-turn drain (a running slot and a live sibling are left alone). A child parked at the spawn approval does not hold user messages either: `running_agents_for` marks its row `awaitingSpawnApproval` (`_parked_at_spawn_approval`), because it has no process, the reaper never flags it stalled, and it may never start; once approved it holds like any running child. The user closes it from the UX (per-row stop / Stop-all), and the parent is told: a flagged stall outside any tool call, not read as working, sends it a health notice (*Health notices to the parent*), and a positive run deadline still applies. A WATCHDOG stall (`EVENT_COMPLETE` with `error: tool stall`) is a different signal and IS acted on: see *Stop reason → state*. |
| `_SYSTEM_PREFIX` | (string) | Injected before task text to prevent spawn recursion, on every run but one whose spawn named a registered agent (`turn_session.takes_focused_prefix`). It says not to create other agents unless the task tells the run to: against a bare ban, a run asked for helpers of its own saw two orders that clash and did neither. The same test builds the run with `spawns_forbidden`, so Kiro Crew's own contract leaves out its sub-agent span (`test/test_subagent_spawn_span.py`), and starts the session as a `"focused"` run (`subagent_run`; `"named"` for the others), so on claude the session leaves out `Agent`, `Task`, `Workflow` and `AskUserQuestion`, a named run's `AskUserQuestion` alone (claude-code-provider, *The built-ins a sub-agent run leaves out*) |
| `_NEXT_TASK_NOTE` | (string) | Opens the message of every continued run (`SubagentInfo.conversation_key` is set: `spawn_continue`, a retried follow-up, a restart resume), before `_SYSTEM_PREFIX` and for a named agent too (`turn_session.task_message`). The restored history still holds the task before this one, and a child read that task's limit on its own reply ("do not name the file") as still in force and refused to answer the next one. The sentence is conditional, because a run cut off by a restart or a limit is continued the same way with its task unfinished. `info.task` and the text skills match stay the caller's. Pinned by `test/test_subagent_next_task_note.py` |
| `COMPLETION_KEEP_DEFAULT_CHARS` | 3000 | Default character cap for the completion event injected into the parent session (configurable via `agent.completion_keep_chars`). Lives in `context_management.py` alongside the helper. |

### Turn Limit Resolution Chain

Priority (highest wins): **per-spawn `max_turns`** → **the manager's `default_turn_limit`** → **shared default (0, no limit)**. The gateway builds its manager with no `default_turn_limit`, so in a running gateway a spawn's own `max_turns` is the only turn limit; the constructor parameter stays for embedders and tests.

A value of `0` means "not set" and falls through to the next level; at the last level it means no limit. Implemented as `SubagentManager._effective_turn_limit()`, shared by the enforcement path in `_run_inner()` and the timeout/reap error strings (`_timeout_context()`). With no limit the run neither warns near the limit nor stops at one, and a run's child-origin permission requests are bounded by `limit_bail.UNLIMITED_TURNS_CHILD_ESCALATION_LIMIT` instead of three times the limit. There is no upper bound on a per-spawn value.

The limit counts the run's own tool calls that need approval, once per call rather than once per permission request (`limit_bail.OwnCalls`). An auto-approved call raises no request and bumps `tool_count`, not `turns`. The second request whose tool call id belongs to a counted call that has not finished adds nothing, so a call that asks twice is one turn: KAS asks for an `execute_bash` call that passes `cwd` twice on the call's one id, for the command and then for the directory ("List Directory"). Each request past the second on one id costs a turn again. A counted id is forgotten at its call's terminal result and at the start of every prompt, so a later call that reuses an id counts again. The ids are held in two of the ACP layer's bounded open-call sets (`InFlightIdSet`, `MAX_ACTIVE_TOOL_CALLS`), one for the counted calls and one for those whose free repeat is spent. A request whose id the counted set evicted, or that has none, counts on its own; an id the spent set evicted gets one more free repeat. The first eviction in a prompt logs one WARNING naming the run. Child-origin requests keep their own per-request bound.

Before the limit, the run warns the model once (`limit_bail.warn_near_turn_limit`). With the request for its own tool call after which at most three remain (`TURN_LIMIT_WARN_CALLS`; the first call when the limit is 3 or less) still unanswered, it steers a host notice into the running turn. The notice names the limit and the calls left, and asks the model to write its final result now. The steer goes through `deny_notice.steer_notice_into_refused_turn`, so only a harness whose steer reaches the running turn gets it (`supports_refusal_steer`: kiro and KAS), bounded and best effort. The model reads it at its next inference inside the same prompt, so it adds no prompt and changes nothing about the limit's ending (step 8 of the run flow). A child escalation never carries the notice.

Having no tool-call limit does not disable the reaper, cancellation, the credit budget
or provider stall handling. The settings that bound a run are the credit budget
(`agent.subagent_max_credits`) and the optional deadline (`agent.subagent_timeout_secs`).
There is no turn limit setting: `agent.subagent_max_turns` is a retired key
(`config/resolution.py` `_SECTION_KEYS_RETIRED`), ignored at load and dropped on the
next save or locked write. A stored value other than one a build wrote as its default
(0, 100, 1000) is named once at load (`warn_retired_section_keys`). The Settings save
(`PUT /api/config/kirocrew`) does not accept it: a body carrying only that key gets
`400 no recognized settings provided`.

### Health notices to the parent

With no limit by default the parent model decides what a quiet child needs, so the
reaper tells it. `subagent_manager/health_notice.py` builds the notice
with the `[Subagent health notice]` prefix, run ID, running and idle time, tool call
count, live credits, the `LivenessOracle` verdict and its reading time when a reading
exists, and fixed text dating the observation and directing the parent to `spawn_status`
before using `spawn_steer`, `spawn_stop` or `spawn_continue`. The parent uses `spawn_status`
to inspect the last tool and read the transcript for task context and evidence of progress.
The oracle's diagnostic evidence text stays in the reaper log. One thing sends it:
`_maybe_flag_stall_impl` when it sets `stalled`, and only while no tool call of the run is
stored by `toolCallId` (`info._tool_tracker.any_active` is false) and the reading the flag
was set on is not `working`. A native child's own call does not count because its result
never reaches the run loop. The run's own native dispatch (a KAS subtask or Claude Task
call) counts while the child works. A matching terminal KAS roster row retires the KAS
dispatch. The reaper still flags a run that does not qualify for a notice (the card's
badge, the slow-command note and the
held-message release are unchanged, `_SUPPRESS_CEILING` included); only the parent is not
woken. A run inside a tool call is waiting on that tool, not idle. A call that hangs is
the session's tool-stall watchdog's to end (*Stop reason → state*, `error: tool stall`): the
dispatch loop reads the same `LivenessOracle` and acts at once on `dead` or `stuck_input`,
at `watchdog.tool_stall_suspect_secs` on `unknown`, and at `watchdog.tool_stall_hard_cap_secs`
on an unattributable `working`; the run's completion then reaches the parent. Two calls
are left running with no notice: a matched shell child that stays alive (the oracle reads
`working`, which the watchdog never cuts, so a command blocked forever on a socket is told
only by the card's badge), and a call blocked on input under `agent.interactive_command_policy`
`wait`, which keeps the turn open for the person's input by design. A positive
`agent.subagent_timeout_secs` bounds both. A long run
that is not stalled sends no notice: the parent reads any child with `spawn_status`, and a
run that keeps working is bounded by its credit budget. The running time shown in the notice
excludes time parked on a usage limit, including a wait still in progress. A run sends at most `NOTICE_MAX_PER_RUN` (12), at least
`NOTICE_MIN_GAP_SECS` (600 s, monotonic) apart. Only a delivered notice counts toward the
cap; every attempt, delivered or not, starts the gap, so an unreachable parent is tried at
most once per gap. A stall notice flagged inside the gap or declined stays owed
(`info._stall_notice_owed` keeps the verdict and reading time for
`Liveness check at HH:MM:SS UTC`), but the reaper sends it after the gap only if the run
is still silent past the stall threshold at delivery. A usage-limit wake ends a stall
through `_touch_activity`, and so does a sweep that finds a stalled run with fresh activity
stamps: the badge and the owed reading go and nothing is sent, and a later silence is read
afresh. The notice is the manager's
`_on_health_notice` callback (constructor argument `on_health_notice`, None sends none).

The gateway installs `_health_notify` (`slack/gateway_runtime/subagent_wiring.py`). Only a
dashboard chat is woken: the parent key must be a `dashboard:` one whose tab runs on that
exact session. A cron, channel or sub-agent parent is not one, with or without a tab that
shows it, so nothing is sent and it hears of the run only from the completion; a
wedged run under such a parent that spends no credits is ended only by a person. The chat must be idle
(no running turn, no queued message, not held by Pause all), and the fact the notice
states must still hold. The manager, gateway and queue drain all use `notice_fact_holds` to
reject a run that is done, has claimed its ending or is being stopped, and a stall notice whose `stalled` flag is no longer true, whose run is in a wait of Kiro Crew's own (`crew_owns_the_wait`: a tool approval, prompt-start hooks, a usage limit, its own background jobs, a park a dependency adapter reported once the run has given up its lane slot for it; the test the reaper applies before it flags a stall), whose run has a tool call stored by `toolCallId`, or whose reading (`info._stall_notice_owed`, kept until delivery) is `working`. The
notice is then appended to the empty queue under
`SUBAGENT_HEALTH_PROMPT_KIND` and started at once by the queue drain
(`session_deliver.drain_behind_waiting`), the one dispatcher of kind-tagged injections, so
no turn is started by hand: the drain reads the slot's admission under its lock (a closing
tab, a Stop, a sign-in hold, shutdown), bounds the turn by the chat's time limit, draws the
`inject` row (`injectKind: subagent_health`), never mirrors it as the person's words, and
names the turn's actor from the kind (`_QUEUE_KIND_ACTORS`: `autonudge`, so the crew log
and the turn's sound read it as automation and no person-only path runs for it). The entry
carries `commands_off` and `expansions_off` for this automatic prompt, and a recovery's
replay keeps both. The entry also names its run
and reason (`SUBAGENT_HEALTH_META`): the drain waits for the slot's lock, the child can end
or stream again in that wait, and `steer_queue._drop_stale_health_notices` reads the run
again at the drain's last synchronous point before the dequeue, beside the resource-wake
sweep, and drops a notice whose run ended, streamed again, started a tool call or is no
longer this session's child. A notice is never left in the
queue, because a waiting notice can outlive the fact it states: a busy or paused parent
declines before queueing, and an entry the drain would not start is taken back. A parent
its person stopped declines too, and the same sweep drops every notice queued on a tab a
Stop holds (`stop_report_hold.holds`): Stop keeps the tab's sub-agent reports for its
next turn, and a notice about one of those children starts no turn before it. A declined
notice is offered again after the gap.

Once started it is an ordinary gateway prompt to the turn engine: a provider failure
retries or recovers it as it does a heartbeat prompt, since opting out of that ladder would
drop a notice the engine can still deliver. The text allows for it: it is a dated
observation ("what was seen at HH:MM:SS UTC"), says the run may have resumed or finished
since, and tells the parent to read `spawn_status` before acting, so a retry that lands
after the child moved on states nothing false and costs one status read. Regenerate does
not offer it (`_RERUN_INJECT_KINDS`): a person asking for another reply reads the live
state with `spawn_status` instead. Nothing is stopped by a notice.

### Memory, not a count cap, bounds concurrency

When `agent.max_subagents == 0`, `compute_max_subagents()` answers
`agent.subagent_auto_max` (never below 3): 64 by default where chats share an
engine; where they do not, `limits_off.unless_unshared` returns 32
(`DEFAULT_SUBAGENT_AUTO_MAX`) unless the owner stored 3 to 63; the loader clamps
a stored 64 or more to 64, which reads as the default and gives 32, so the route to
more is an `agent.max_subagents` pin. A KAS gateway whose chats cannot share by
structure (`limits_off.STRUCTURAL_REFUSALS`: `kas_engine_not_shareable`, an engine
below the sharing floor or KAS machine mode, and `mcp_registry_governed`) keeps 64:
`unless_unshared` keeps count limits lifted there, and the agent budget prices each
own-engine start (pinned by `test_subagent_auto_cap_bound.py::
test_a_kas_engine_that_cannot_share_keeps_64`). A start, root or nested, on a backend outside
`chat_runtime_sharing_fabric.SHARING_ON_BY_DEFAULT` (a `spawn_run backend=claude`, a crewmate
pin) on such a gateway also waits (`fairness.root_start_ok`; the child reserve stays the roots' alone), at the gate and in the pump's pick, at main's cap for its own backend
(`admission/start_backend.main_cap`: 32, or the owner's number), against which only running sub-agents that
are main-capped themselves count (`fairness_fabric.waits_for_main_cap`: a KAS run, and a run that yielded
its slot, do not). A run's backend is the one it starts on, read once and kept
(`SubagentInfo.start_backend`; a failover hop drops it, so a run moved off KAS counts where it now
runs); a queued row's is kept on the row (`_start_backend`, process-local like `_lane`: popped
before `spawn` and left out of the stored row). The gate keeps it on a start that shares its
parent's process (`fairness_fabric.keep_start_backend`), and any other row, a refill or a
re-queued one, is resolved once at its first pick. A resident run's resume asks the same cap as a nested start
(`fairness.resume_ready`): a held one stays queued in its place, the pump's resume phase goes on
to the next ready one and then the pick, and it is granted once a main-capped run ends or yields.
Where the gateway keeps main's auto cap (`unless_unshared`: the fabric off, a claude or codex
gateway) none of this reads anything, since the gateway's own cap is main's. A KAS start meets only
the gateway's own cap, as before. On macOS the pressure hold is
not read for a start whose floor is lifted (a KAS one), so it leaves the gateway-wide episode and the
held claude rows alone. The gateway's own read (the chat pre-warm's, `memory_pressure_hold_active`)
is lifted too, and it also leaves a held row's label, the hold and its episode as they are
(`gate_pressure._memory_pressure_hold_impl`); the read for that row's own backend ends them. A
start that shares its parent's process is judged for that process's backend, not the gateway's
default, at the gate, the pump's pick and the release alike (`fairness_fabric._judged_backend`):
on a KAS gateway, a sub-agent sharing a Kiro CLI parent's process keeps the spawn floor
(`fairness_fabric.floor_lifted_for`) and the pressure hold (`fairness_fabric.pressure_for`), and
the pick passes over it while held without re-entering the gate. No start's floor is lifted
while the host is at or below main's danger line (`AgentBudget.below_danger_line`,
which on the event loop answers "below" while the last reading is missing or over 60 s old: the
gate then stops for a reading on a worker, as on main, and `_spawn_after_memory_read` waits for
the budget's too before the gate is asked again; Linux and Windows): a KAS start waits on the spawn floor there, as on main. A shared row refilled from the
store carries no kept backend: its first pick reads its own, and the gate's re-entry keeps its
parent's. With the runtime fabric on, the manager also watches
`agent.acp_backend`, `agent.chat_runtime_sharing_harnesses` and `dashboard.feature_previews`
and re-resolves the cap on a live switch of them; off it watches main's `LIVE_CONFIG_PATHS`, and
`SIZING_CONFIG_PATHS` is main's six keys.

With the runtime fabric off, admission, the run and the turn take main's path. The
`_FairnessMixin` seams (`resume_ready`, `root_start_ok`, `keep_start_backend`, `floor_lifted_for`, `pressure_for`)
answer main's value without importing the fabric, and their fabric half lives in
`subagent_manager/admission/fairness_fabric.py`. A run's agent-budget slot is
`admission/start_backend.run_held`, which `run_lifecycle._run_impl` enters only with the fabric on;
a start that turns dedicated on KAS raises it to a KAS engine's three slots before it launches
(`start_backend.dedicated_on_own_engine`, [session.md](session.md), *Agent budget*).
The turn body's park, retry sleep, shared-slot check and throttle lesson go through `turn_session`
seams that load `turn_off_cap` only with the fabric on. Off, `run_start` shares a sub-agent on a
process holding an unconfirmed close, takes no budget weigh before a dedicated start and writes no
parent MCP scope, as on main. A home storing the old default 32 adopts 64 once
(`config.superseded_defaults`, `auto_adopt`); a 32 stored after that wins. It is
a fixed runaway bound, not sized from host memory: memory is the agent budget's
job (`agent_budget`, every start priced at grant), and where chats do not share
the spawn floor (*Memory guard*, below) also queues starts that would not leave
`spawn_min_memory_gb` free. `subagent_count_ceiling`, the boot path's reader,
gives the same figure from config alone. In the agent budget's line a run waits
as its parent's child; one a person's own turn spawned (depth 1,
`SubagentInfo.person_child`, latched at the spawn's first entry from the class of
the turn holding the parent's permit, written by the field's default inside the
admission call, and carried by every re-entry) waits ahead of every other child, and any other
whose parent holds a slot waits next, both ahead of aged background work
([session.md](session.md), *Agent budget*). `agent.subagent_queue_max_wait_secs` bounds that line as
main bounds its own: main never ends a start that waits for a slot, so only the time a run waits for
memory (the host at or below main's danger line) counts (`start_waits_fabric.bounded`), and its
parent reads `QUEUED_WAIT_EXPIRED_TEXT`. A claim its account's throttle or learned cap holds waits
on, with a whole wait for memory left once the hold ends. A count sized from the
same memory on top of the floor -- and an adaptive execution cap that started
at 4 and halved on loop lag or low memory -- is what throttled a second chat's
subagents behind the first chat's wave while memory was still free. The ceiling
still bounds what the floor does not model: provider 429 storms and fd / PID
exhaustion ([adaptive-concurrency.md](adaptive-concurrency.md) cuts beneath it
on those). Where `_available_memory_gb()` cannot read host memory at all the
floor fails open, so the count is the only guard left and the auto cap is 3.
A floor the operator disabled (`agent.spawn_min_memory_gb <= 0`) admits every
start the same way, so there the auto cap is sized from host memory
(`compute_memory_sized_parallel_cap`, the TaskRunner's auto figure), and the
floor switch plus that figure's inputs (`subagent_mem_buffer_pct`,
`subagent_cost_gb`, `session.pool_size`) are live sizing paths.

Every consumer of the resolved cap (`resolve_max_subagents`, never 0) has a
defined figure: the manager's ceiling; the `{{MAX_SUBAGENTS}}` prompt token
and the spawn tool descriptions, which also say each start waits until host
memory can hold it; `resource_status`; the dashboard's `subagent_cap` readout
(`/api/system`, the resolved cap, explicit pin included); and the MCP
gateway spawn gate's ceiling, raised to it
([adaptive-concurrency.md](adaptive-concurrency.md), *The spawn gate's ceiling
follows the subagent ceiling*). The TaskRunner's auto
`taskrunner.max_parallel_steps` keeps a memory-sized figure,
`compute_memory_sized_parallel_cap` (`[3, subagent_auto_max]`), because no
per-start floor prices a TaskRunner step ([taskrunner.md](taskrunner.md)).
Workflow agent concurrency stays the dashboard's fixed 4, and a non-positive
figure is bounded there, never read as unlimited ([workflows.md](workflows.md)).

**Accepted residuals.** Under an explicit `max_subagents` N, a start parked on the spawn-approval prompt holds its
running slot for as long as the prompt is unanswered (`pump.py`'s released-start
path re-enters with its slot already held), so N unanswered prompts hold all N
slots; with the auto ceiling the same parking costs slots no one is short of.

The available-memory reading itself is `_available_memory_gb()` (the TaskRunner
figure and the unreadable-host fallback), dispatched per operating system (see
`dynamic-subagent-sizing.md`); the spawn floor reads the same sources through
`check_memory_available`:

- **Linux** — `/proc/meminfo` `MemAvailable`, then clamped by cgroup headroom.
  `check_memory_available` does both reads, and `_available_memory_gb()` returns
  its figure, so one reading walks the cgroup tree once.
  `/proc/self/cgroup` and `/proc/self/mountinfo` locate the process's v1/v2
  memory controller, including bind mounts. The tightest readable headroom
  across its cgroup and visible ancestors binds; each limit uses usage from
  that same level. V1 ancestors bind when `memory.use_hierarchy` is enabled.
  A finite limit with unreadable or invalid usage contributes zero headroom:
  spare capacity cannot be established. The spawn that this defers says so
  rather than reporting a figure: its detail reads `memory headroom unknown: a
  finite cgroup memory limit is set but its usage is unreadable; restore read
  access to memory.current / memory.usage_in_bytes`, and the
  `deferred_low_memory` SEL row carries `cause: cgroup_usage_unreadable`
  (`MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE`). Measured zero usage retains the full
  limit as headroom. Missing discovery retains the conventional root-path
  fallback; ancestors hidden above a mount cannot be measured. The walk is
  `_container_cgroup_reading()`, which also returns the tightest finite limit.
  Its `scope` picks the levels: `own` counts every one; `agents` counts only
  the levels that bound agent work, those the slice is at or under and those
  at or under the slice (all of them when no slice sits under the mount being
  walked, when this process does not wrap its spawns into the slice
  (`_agent_spawns_wrapped`, the checks `cgroup_scope_argv` makes), while an agent
  it started unwrapped still runs (`unscoped_agents.unscoped_agent_running`), and
  every v1 level), so a process inside the slice counts every level; `gateway` counts the rest, a cap on the gateway process alone such as
  a pod unit's `MemoryMax`. `_container_cgroup_available_gb()` is the `agents`
  headroom, the one the spawn floor and the posture read;
  `gateway_cgroup_levels()` is the `gateway` reading, one `(limit, headroom)`
  pair per level, that `resource_status` reports and never gates on. Session
  import admission reads `own` through `session_transfer._cgroup_memory_bounds()`,
  and the dashboard's `/api/system` reads `agents` through it (`agents=True`).
  Usage at every
  level is the working set: `memory.current` (v1 `memory.usage_in_bytes`)
  minus the group's clean page cache (`active_file + inactive_file -
  file_dirty - file_writeback` in v2 `memory.stat`, the `total_` keys in v1),
  floored at zero, via `_working_set()`. The kernel reclaims both file lists
  before it throttles at `memory.high` or OOM-kills at `memory.max`, so
  counting either as used made a slice full of build cache read as near 0 GB
  free. Dirty and writeback pages must reach disk first, and `shmem` (tmpfs)
  sits on the anon lists, so all three stay used. An unreadable `memory.stat`
  subtracts nothing. The agents slice's own ceiling
  (`min(memory.high, memory.max) - working set` on `kirocrew-agents.slice`,
  read via `_agents_slice_available_gb()`; while spawns are wrapped or the
  reader runs inside the shared slice, the tightest of this instance's own
  child slice, where a pod puts its `MemoryMax`, the shared slice and its
  parent `kirocrew.slice`) is a second clamp: the slice is a
  sibling of the gateway's cgroup, not an ancestor, and the walk never reads
  `memory.high`, so the slice term is what lets the posture go `critical` on
  a bare host whose `MemAvailable` is still large while agent process memory
  has filled that ceiling. When the memory controller is out of view
  altogether (the topmost visible cgroup is a child cgroup whose
  `cgroup.controllers` has no `memory`, no v1 memory hierarchy is in view, and
  neither `cgroup_disable=memory` nor a `memory` row in `/proc/cgroups` with
  `enabled` 0 shows the controller off; a missing row is no evidence, as Linux
  6.12 kernels built without `CONFIG_MEMCG_V1` list none),
  `_available_memory_gb()` and the spawn gate still read the host's
  `MemAvailable`. An ample host reading reports posture `unknown`; tight and
  critical host readings keep those postures. `resource_status` names that the
  container's memory limit cannot be read from this cgroup view. Its spawn-floor
  line names the same gap beside the host figure; the gate keeps its existing
  comparison, so visibility adds no hold. `ResourceStatus` keeps that
  visible-figure classification as `decision_posture` for admission, notifier
  state, the memory guard and the AutoNudge boot pacer. `out_of_view_memory_pressure_file()` names that
  cgroup's `memory.pressure`, and `out_of_view_memory_stall_us()` reads its
  `full` `total=`, which the memory guard turns into the share of time stalled
  between two samples (`rfc-host-memory-guard.md` §4.1). Both are None whenever
  any memory accounting is in view or the view's `cgroup.controllers` or
  `cgroup.events` is unreadable; the stall reading is also None when
  `memory.pressure` is unreadable or its `full` `total=` is missing or malformed.
- **macOS** — Crew's one macOS figure, `platform_compat.macos_available_pages`
  (`_macos_vm_reclaimable_pages` delegates to it), from the Mach
  `host_statistics64` syscall through `ctypes`/`libSystem` with the `os.sysconf`
  page size: free, file-backed and purgeable pages, and the anonymous active and
  inactive pages as far as swap can still take them
  (`platform_compat.macos_swap_headroom_bytes`). While swap can grow that is free +
  active + inactive, the kernel's own figure, which `memory_pressure` prints as the
  free percentage; when the swap volume fills it falls to what can be reclaimed
  without swap. `platform_compat.host_available_mib` and the spawn floor read the
  same figure (below).
  This is **in-process, non-blocking, no subprocess** — required because the
  probe runs on the gateway event loop at startup and the spawn-audit guard
  rejects unrouted subprocess spawns. A reload re-runs it off the loop
  (`asyncio.to_thread`), since by then the loop is serving turns.
- **Windows** — `platform_compat.host_available_mib`, converted from MiB to
  GiB: the smaller of available physical memory (`ullAvailPhys`) and commit
  headroom (`ullAvailPageFile`, commit limit minus commit charge) from one
  `GlobalMemoryStatusEx` call, because a new process must commit what it maps.
  A successful call answers at least 1 MiB, so exhausted commit headroom reads
  as a full host, not as `0` ("unknown", which skips the floor); only a failed
  call answers `0`. `system_memory()` still reports
  physical RAM for the dashboard and the sandbox. An unreadable
  result returns `-1.0`, and the auto cap falls back to the legacy floor of 3.
- **Other** — no probe yet; returns `-1.0`, and the auto cap falls back to 3.

Hard floor: the auto cap is always ≥ 3 — `compute_max_subagents` floors
`subagent_auto_max` at 3 and the config loader clamps it UP to 3 (with a
warning + `config_bounds_clamped` SEL event, mirroring the > 64 ceiling clamp).
Zero remains the auto sentinel; an explicit `max_subagents` pin is clamped to
3..64 (and dashboard writes must also fit under the configured
`subagent_auto_max`). The floor of 3 for an explicit pin is kept as it is.

The per-spawn `spawn_min_memory_gb` admission gate (`check_memory_available`)
uses the same cgroup headroom on Linux and native memory readers on macOS and
Windows. A known cgroup bound still applies when the Linux host reading fails;
readings fail open only when neither host memory nor a finite cgroup limit is
available.

On macOS the gate reads the same figure as the posture and the auto cap
(`_macos_available_memory_gb`). macOS compresses or swaps idle app pages on
demand, so a sum of only free and cache pages read a healthy Mac with large
wired and compressed figures as nearly full, refused every start and said
memory was tight while Activity Monitor showed green pressure. The real
shortage signal on macOS is the kernel pressure level, and the gate's pressure
hold below reads it. `test_subagent_macos_probe.py` pins the figure against a
`vm_stat`-shaped sample. Windows keeps `platform_compat.host_available_mib`
(`_host_available_gb`). This replaces the tighter floor figure from #21574
(free + purgeable + file-backed inactive pages), so on macOS the floor, the
TaskRunner's memory-sized auto value and the auto cap with the floor at 0 all
see more memory than before. That figure does not drop as our own runtimes
start, so each reader takes them off it: the floor (root and nested starts
alike) charges every running sub-agent of ours its own price after it settles
(a dedicated runtime its runtime price, a shared session its shared price), and the TaskRunner's memory-sized value and the auto cap with the floor
at 0 size from the figure less what our settled runtimes and shared sessions
hold
(`_settled_runtime_hold_total_gb`, summed over every live manager in
`_MEMORY_PRICE_HOLDERS`). The posture (`resource_status`) still shows the
kernel figure. The pressure hold stops only root starts, and only while one of
this gateway's dedicated runtimes runs; a first start, nested starts and
TaskRunner sizing on a Mac that is really short see only the floor figure.
Because the posture can read AMPLE while the floor holds every start, the
`resource_status` tool also reports the floor on the gate's own figure
(`resource_status.spawn_floor_reading`): the floor, that figure, and the bar the
cheapest top-level start must clear with nothing warming (the floor plus the
shared price of the cheapest dedicated start the gate prices: the lowest of the
unlearned price and any local bucket's learned settled figure, never under
`subagent_cost_gb`), a lower bound since the warming reserve lives in the
gateway's manager. When that bar is not met the tool says
new top-level subagents cannot start and that they wait in the queue, in place
of the AMPLE guidance. Both numbers print at two decimals; a blocked line
rounds the figure down and the bar up, so the figure shown is always below the
bar shown. For a session bound to a remote workspace no reading is
taken and nothing is reported blocked, since the gate prices that session's
children without the floor.

#### Memory guard: what must remain after the start

`agent.spawn_min_memory_gb` (default `DEFAULT_SPAWN_MIN_MEMORY_GB`, 2.0 GiB) is the
memory that must remain available AFTER a start is admitted; `0` disables the
floor, the reserve and the host reading together (no read is taken, so an
unanswered one cannot hold a start back). When enabled, the per-spawn guard adds
`_startup_memory_reserve_gb` to it, so a start is admitted only if
`available − Σ outstanding start prices − price(this start) ≥ spawn_min_memory_gb`.
`available` counts at two decimals: `check_memory_available` rounds its reading
before it compares, and the gate's inline path takes that verdict while its
off-loop path, the dedicated top-up, the memory wake and the `resource_status`
floor line compare the rounded figure it returns, so they all decide alike; a
reading within 0.005 GB of the bar counts as the figure it rounds to.
Below that a spawn waits in the queue (`low_memory`), durable or not; a capacity
verdict never fails it, but the wait is bounded by `agent.subagent_queue_max_wait_secs`
(§ Durable task queue, "A memory deferral has a max wait"). With the runtime fabric on the
agent budget's line is that wait and `agent_budget.hold` applies the same bound to it; a claim
its account's throttle or learned cap holds is not waiting for memory, so it waits on. The governance, cwd and memory-identity checks that run
earlier in the same gate are refusals and stay refusals. A non-durable
`low_memory` wait (an incognito or temporary start, or any start with no store)
lives only in the in-memory window, so a gateway restart drops it like any other
in-memory queued entry: the id the parent was handed is gone after the restart,
and no completion arrives for it.
`test_spawn_admission_verdict_census.py` pins the complete set of verdicts the
gate can give at defaults (its SEL outcomes and those written elsewhere on the
spawn path, its wait labels, every refusal text `spawn_impl` can return, and
what each capacity and policy condition returns), so a new gate or a new
refusal goes red there first, whether or not it writes an SEL outcome. A durable
deferral the store could not write (no row behind a `_queue` entry, or the store
unavailable for the write) is the one memory-path refusal, and it is the
store's verdict: `error_code="task_store_unavailable"`, worded as the store
failing to record the wait, with the memory figures as context.

**The floor is read off the event loop.** The reader walks cgroup files on
Linux. The event-loop entries (`spawn_async`, so `/api/spawn`, channel and app
spawns, and the coroutine pump re-checking a queued row) pass
`_stop_before_memory_read`: the gate runs every policy check, computes the bar,
and returns a `MemoryReadPoint` (bar + params) with nothing reserved. The caller
reads the host on a worker (`_host_memory_reading_off_loop`, bounded by
`_HOST_READ_OFF_LOOP_SECS`) and re-enters with `_memory_reading`. There is no
on-loop fallback: a worker that misses the bound, or a pool that cannot start a
thread, comes back as `MEMORY_CAUSE_READ_UNANSWERED`, and the start waits as
`low_memory` ("memory headroom unknown"), re-checked after the admit wait. An
unanswered read is never the reader's "unmeasurable" -1, which fails open. The
read is single-flight per process, whatever the bar: the figure and its cause do
not depend on it, so a caller that arrives while any read is in flight awaits
that one (shielded, so its own timeout never cancels it) and compares the figure
against its own bar. The bound ends a caller's wait and not the worker, and the
bar differs per agent bucket and moves as warming rows settle, so a reader that
hangs would otherwise take one more executor thread at every re-check and for
every distinct bar. The
re-entry re-runs the policy gates on every path, so a governance change made
during the read still refuses it; only the batch count and the row write are not
repeated. A refused spawn whose row already exists has that row failed in the
same step (`_refuse_row` -> `taskq_fail`): a drained row, and a row `spawn_async`
committed before the read (`_store_accepted`, the default persistent path). A
committed row is failed the same way when gateway admission closes during the
read, so a row the caller was told was refused never runs once admission
reopens. That `failed` write is a SETTLE, not a posted write nothing waits for:
`taskq_fail` runs ONE tracked store task (`_settle_refused_row`) covering the
write and its verification, recorded under the row's id in the slot the accept
path already awaits (`_pending_defers`), and every refusal path that returns a
row the store holds -- `spawn_async`'s accept `finally`, the dispatcher's
claimed re-entry on its not-registered branch (`claim_and_start`), and its
drained non-claim branch beside `finish_parked_defer` -- awaits it
(`await_pending_defer`) before the refusal is handed back, and a drained or
memory-expired refusal's terminal record -- the `done` entry `GET
/api/spawn/{id}` reads -- is registered by the settle's completion
(`register_refused`), not at the refusal. A refusal published over a row still
ADMITTED is the one state `reconcile_on_boot` requeues without asking, so the
refusal is HELD until the row reads terminal. Store contention is
routine, so the retry has no count bound: it paces like a state re-read, backs
off to a 2-second cap (`_SETTLE_RETRY_BACKOFF_CAP_SECS`), warns once that it is
holding, and stops only on an answer a retry cannot change (the row reads
terminal, or a healthy store refused the edge) or when the store is gone; only
the store's typed failure (`TaskStoreUnavailable`) is retried, and any other
exception from the write is the row's, not the store's, and ends the settle
with a warning rather than holding the dispatcher on a write no retry can
land. Every awaiter joins the task SHIELDED and the entry outlives a cancelled awaiter, so a
later awaiter of the same id joins the same task and `cancel_all` drains it at
shutdown. For a `persistent` run the settle writes the refused run's tombstone
(`write_refusal_tombstone`, `cause="refused"` -- `REFUSAL_TOMBSTONE_CAUSE`, a
cause no run that started can leave behind) FIRST, where the store cannot
reach: the boot reconcile asks the artifact probe before it requeues an ADMITTED
row AND reads it for every row left QUEUED ([taskq](taskq.md) § Reconcile-first
boot), and that tombstone is the probe's `REFUSED` -- a `failed` for the row,
and one of the two endings the queued pass acts on (the queued-stop marker is
the other) -- so a store wedged for the whole
shutdown drain still ends with the row settled on the next boot -- whether the
refusal found the row claimed or, as the memory-pressure expiry does, still
queued, and never started under an id whose tombstone already records an
ending. The join has one bound, for a `persistent` run only: once that
tombstone is confirmed on disk (written and read back) and the store has
refused the `failed` write `_STATE_READ_ATTEMPTS` times, the awaiters are
released on it, the verdict the next boot settles the row on either way, while
the settle keeps retrying the store write behind them. With no tombstone (a
memory-only run, a write the disk refused) the `failed` write is the only
durable verdict and the CALLER's hold (`spawn_async`) has no bound: a refusal
published over a row nothing durable records is one a restart reverses. The
DISPATCHER's wait on the same settle (`_dispatch_async_impl`, `claim_and_start`,
`await_pending_defer(dispatch=True)`) ends at the read bound tombstone or not:
the pump runs its picked rows one at a time, and the store converts every
`sqlite3.Error` into `TaskStoreUnavailable`, so a write that fails for one row
alone (a damaged page) while every other row's claim succeeds would otherwise
hold every row behind it. Past the bound the row stays in `_pending_defers` and
so out of the refill, its terminal record stays unregistered
(`register_refused` is attached to the settle), and the settle keeps retrying:
nothing is published early, the pump just stops waiting. A defer write (`taskq_defer_posted`) is awaited the same way: its
awaiter publishes `queued` on return, and a row whose `next_run_at` is still in
flight at that point is one a restart dispatches at once. `spawn_async` hands the re-entry the parent's declaration and the
agent check it read off the loop (`_parent_spawn_policy`, `_agent_check`), so
neither the allowlist vet nor agent validation scans the agents directory on the
loop. A spawn with no row to write (non-persistent, or the task queue off) runs
both passes with `_child_registration=False` and awaits
`taskq_child_registered_async` itself, as the durable path does, so the W3
registration's ledger reads never run on the loop. The fit is decided on the loop against the bar recomputed
then, so a start admitted during the read is charged. On a running loop the pump is
the coroutine with or without a store, so the timer that re-pumps an in-memory wait
(the task queue off) never reads on the loop either. Synchronous `spawn()` callers, and
the inline pump (no running loop, or `pump_off_loop` off), still read on the calling
thread.

**A popped row with no durable record.** The coroutine pump pops a window row,
awaits the resume grants of the same pass, then awaits the row's off-loop reads
(parent policy, agent check, the floor) before the gate starts it. A durable row
survives that gap in the store, and its claim re-checks a stop. A row with none
(incognito or temporary memory, or the task queue off) is held in
`_undurable_in_dispatch` from its pop until the gate takes it, as its only copy.
Every stop path finds it there: `cancel` through `_unqueue`, and Stop all and
the parent-end snapshot through their selection. The pump checks the entry after each
await (the read's re-entry through `_spawn_after_memory_read`'s `proceed`) and
does not start a row a stop took, whether the stop landed during a grant or a
read. A raise in the gap (a pool that cannot start a thread, in a read or in a
grant ahead of the dispatch) puts the row back at the front of the window, not
eligible again until the admit wait passes (`_requeue_undispatched`), instead of
dropping it. Every read of a parent's or a wave's unstarted spawns reads the
entries held there beside the window (`_in_memory_queued_entries`): the queued
lookups, the queued depth and its chip, the pending-work checks, and the wave
helpers (`_batch_pending_in_memory`, `wave_has_live_nested_spawns`,
`_stuck_wave_candidates`). For the whole re-check the row reads as waiting to
start, not as gone.

**Prices.** Decided per start (`_spawn_memory_floor_and_cost` reads the floor and
`subagent_cost_gb` for every caller) and carried on the row as `_start_price_gb`,
so every later admission charges a row at the price it was admitted at:

- **Dedicated, or undecided.** The dedicated projection for the start's cost
  bucket (`_cost_bucket`, `_dedicated_start_price_gb`): the bucket's learned
  settled RSS once it has three readings, capped at
  `_SETTLED_PROJECTION_CEILING_GB`, else `_UNLEARNED_DEDICATED_START_GB`; never
  below `agent.subagent_cost_gb`. The cap and the reading horizon exist because a
  bucket priced out of admission runs no dedicated starts and so never relearns:
  the cap bounds how far a few mis-measured readings raise the bar, and a bucket
  whose newest reading is older than `SETTLED_SAMPLE_MAX_AGE_SECS` (7 days) stops
  counting, so a figure learned under a heavier roster expires on its own and the
  bucket falls back to the unlearned price. A bucket with any reading inside the
  horizon keeps its whole window. A stamp that is not a finite number or lies in
  the future never shows a bucket recent. A non-finite learned figure is
  ignored. These are internal admission prices with no config key of their own.
  The session's MCP roster (`subagent_mcp_roster.session_mcp_roster_gb`:
  0.35 GiB plus 0.13 GiB for each stdio server the default agent spec starts and
  the MCP gateway does not route, read at most once a minute) raises both the
  unlearned price and the cap to that projection when it is larger, because
  kiro-cli starts every such server in each session. It is read from the
  spec, not measured, so bad readings cannot raise it, and a learned figure under
  it still wins. The default roster projects under 1.0 GiB, so a default install
  is priced at the unlearned price; a start it defers is one whose servers would not fit in
  the memory left.
- **Shared.** A start that will take a session on its parent's runtime launches
  no kiro-cli process, but it does launch the agent's MCP servers: kiro-cli
  starts a fresh copy of every declared server for each session, shared or not.
  So it is priced at the dedicated projection less `_SHARED_START_SAVING_GB`, the
  process it skips, never below `_SHARED_START_MIN_GB`
  (`_shared_start_price_gb`), and flagged `_start_priced_shared`. With the runtime
  fabric on, on a KAS parent
  (`_get_parent_runtime`'s `acp_backend`) it is one more session on a live engine,
  `agent_budget.SESSION_COST_MB`: the engine is paid for and dedupes what it may, and
  the dedicated-minus-saving price deferred every shared start at 16 GiB or less. Whether it will
  share is the run's own decision, `_sharing_plan`: template execution, not
  `keep`, `_should_use_session_sharing`, no per-spawn or `agent.role_efforts`
  effort pin for `subagent`, a model (per-spawn, `agent.role_models['subagent']`
  or a routed tier) only where the parent's runtime can put one session on it
  (`_pinned_model_shares`, under
  [Session sharing](#session-sharing-shared-acpruntime)), and no AWS profile split: a run whose
  `cwd` binds another `aws.project_profiles` profile than the binding set on the
  parent starts dedicated so its spawn sets its own profile ([config](config.md)
  § Project AWS profiles). The run resolves its binding off the event loop
  (`_resolve_child_aws_profile`, `asyncio.to_thread`, since `realpath` over the
  mapped directories can block on a stalled mount) and hands the answer to the
  plan, which compares it with `aws_profile_differs_from_parent`. The admission
  probe resolves no path: while a split is possible at all
  (`aws_profile_split_possible`: a binding in the map, or one on the parent) it
  prices the start dedicated. `_should_use_session_sharing` in turn
  requires no `_force_dedicated` (a recovery respawn), no member execution context
  (`execution_context.member_id`, whose capability and prompt documents are
  prepared at launch), `agent.session_sharing` on, no per-spawn
  `backend`, a parent session key, and, as its last term, the
  backend's opt-in `is_session_sharing_eligible`. `_run_inner` takes the shared arm from
  the same plan, so the price cannot follow a copy of the rule. The plan names
  why a dedicated start does not share (`_SharingPlan.reason`, the predicate's own
  reason left on `SubagentInfo._placement_reason`), and `_run_inner` logs one INFO
  line per run, `Subagent <id> session shared: ...` or `... dedicated: <reason>`.
  When `is_session_sharing_eligible` says no, the reason names the check that
  failed, read from the session manager's `session_sharing_refusal`: the parent
  session is not open, it loaded member capabilities, it is marked to restart on
  the current sign-in, its harness hosts no sub-agent sessions, or, on KAS, the first term of
  `kas_subagent_sharing.subagent_host_refusal` that fails.
  Only a real `True` prices a start shared; an unknown answer is priced dedicated. Native
  subtasks (kiro-cli `use_subagent` and similar) never reach this gate.
- **Remote child.** A child of a remote session (`_parent_runs_remotely`, the
  in-memory `session_environment.remote_workspace_for` record set at each
  runtime start) runs only its engine on this machine. Its spawn owes the
  startup reserve without the `spawn_min_memory_gb` floor, it is priced from and
  records its samples to its own `<bucket>@remote` cost bucket
  (`_cost_bucket(..., remote=True)`, `SubagentInfo._remote_workspace`), and it is
  never priced or run shared, because the parent's runtime carries the parent's
  workspace server. A floor of 0 still disables the whole check, and the posture
  gate still applies, because the engine is local.

At defaults with nothing warming or learned: a shared start needs 2.65 GiB
free, the first dedicated start 3.0 GiB, a second while the first warms
4.0 GiB, and a nested start that shares its parent's runtime 2.0 GiB (*Memory
waits: event wake and the per-lane share*; RFC Q12, D4).

**What each outstanding start owes.** The next start its own price. A claim
admitted but not registered yet (a `ClaimPoint` awaiting the taskq writer) is
charged the price its admission checked (`_claim_prices`), and the re-entry that
registers it stores that same price rather than computing a new one nobody
tested; a retained claim keeps its price for as long as it holds its slot; any
other unregistered slot is charged `subagent_cost_gb`. A live row owes its price
IN FULL until it settles (`_row_settled`): two sweeps measured it, or, where
nothing can measure it (macOS has no subtree reading; Windows reads the
lineage-validated tree `platform_compat.proc_subtree_sample` walks there), its
current process's own session answered `_SETTLE_AFTER_SECS` (two sweep
intervals) ago on the monotonic clock (`_first_stream_mono`, tied to the
process's `_rss_generation`, so a laptop's sleep or a respawn never settles a
warming row). No credit is taken for the RSS a warming row already shows: the
sweep reads summed VmRSS, which counts a tree's shared pages once per process
and runs ~1.5x the PSS the prices are in, and a shared row's reading is a share
of a runtime others use (its MCP servers also start after it binds). That
double-counts a warming row's memory for at most two sweeps, toward reserving
more. A settled row owes nothing, since its memory is already inside the
free-memory reading, except on macOS: there a settled dedicated runtime and a
settled shared session each keep owing their own admitted price for as long as
they run (`_owes_price_once_settled`). The macOS figure counts free, active and inactive
pages, and a running runtime's resident pages sit in active and inactive, so the
figure does not drop as our runtimes start; without that charge every settled
runtime would leave the bar and starts would fan out until the compressor ran.
So each start of ours is counted once against the kernel figure. On Linux and
Windows a settled shared row owes nothing. A dedicated row with no
admitted price owes the dedicated projection; a shared one, nothing.
Yielded parents retain their reservation; queued/terminal rows contribute none.
A row parked at the spawn-approval prompt is registered and owes its price while
it waits for an answer.

What the prices are measured against (a `kiro-cli acp` 2.26.1 process driven
with Kiro Crew's own `initialize` / `session/new` shape, sessions added one at a
time, process-tree USS/PSS, which count shared code pages once): an extra session
on a running runtime costs ~0.01 GiB with no MCP servers and ~0.45-0.6 GiB with
the default `kirocrew` agent's roster, every server a fresh process per session;
a dedicated start costs that plus ~0.2-0.35 GiB for its own process, ~0.96 GiB in
all. **The prices are projections**, from those measured defaults until a bucket
has learned its own settled size. A bucket lighter than the default agent (few or
no MCP servers) is over-priced until it learns; an install that only ever runs
shared starts never learns (shared runs are not captured), and neither does one
on macOS (no subtree reading), so both stay at the measured defaults.
Learning a per-session shared price is a follow-up, not part of this guard.

**The learned settled size** is what a dedicated runtime holds once it is up. The
reaper's sweep captures one reading per process (`settled_rss_gb`): the first
subtree sample after the run's own session answered (`_first_stream_started`)
with no tool in flight before the off-loop read, none after it and no activity
during it (`_stall_gen` unchanged). It is read in PSS
(`platform_compat.proc_subtree_sample(..., pss=True)`, summed `smaps_rollup`), the unit the
unlearned price is measured in, because summed VmRSS counts the code pages a tree
of node / MCP-server processes shares once per process and reads ~1.6x high; the
RSS figure stands in only where PSS cannot be read. Not captured: a shared run,
whose pid's tree holds the other tenants and the parent's own tools, and a
dedicated run whose own children share its runtime, whose tree holds their
per-session servers. `_record_cost` writes it as the cost record's `settled_gb`
beside the whole-run peak `mem_gb`, which only the TaskRunner's auto value reads. The
admission side reads the per-bucket p90 of dedicated `settled_gb` (at least three
readings, the newest no older than `SETTLED_SAMPLE_MAX_AGE_SECS`) from
`_learned_settled_gb`, which the reaper refreshes off the loop at start, after a
sweep in which a run recorded a settled reading, and otherwise every
`_SETTLED_REREAD_SECS` (one hour), since readings age out with no new run; the
gate never opens the cost log. An incomplete or failed read keeps the figures it
could not confirm only while the map rests on a read younger than the horizon;
past it the map is rebuilt from what the read saw. A start is never
priced at the whole-run peak or a whole-tree p90: a run's peak RSS is its whole
process subtree, test suites, builds and MCP servers it launched included, and
pricing the next start at that held ordinary spawns at 10 GB+ on a laptop.
`_inflight_tool` is empty only when none of the agent's own calls is in
flight, parallel calls included, so a "quiet" reading never overlaps one of
its running tools. A cancel-recovery
respawn resets the run's sample count and last reading and bumps
`_rss_generation`, which the sweep re-checks after its off-loop `/proc` read so a
reading of the dead process cannot settle the new one; the dead process's settled
reading stands until the new one is captured.

**A shared price is topped up before the start turns dedicated.** A start
admitted at the shared price can still launch a process: `_create_shared_session`
fails with the shared runtime unavailable (not a `session/new` timeout or a
scope admission timeout, which never take that path), or the plan has changed
by the time the run starts
(parent gone, sharing turned off, a role pin set while the row waited). Before
that process spawns, `_ensure_dedicated_start_priced` raises the row's price to
the dedicated projection, so every later admission charges it, and re-checks the
floor with this row at that price. The plain dedicated arm also clears a
`_session_sharing` flag left by an earlier shared attempt of the same run, which
would otherwise hand the process's teardown to the shared arm. Only a row
flagged `_start_priced_shared` is topped up; a dedicated admission whose bucket
learned a higher figure since was checked at its own price and is not re-checked.
Below the floor the start waits with its start clock frozen, re-reading every
`_DEDICATED_TOPUP_POLL_SECS` off the loop (`_host_memory_reading_off_loop`, the
gate's own reader: one read waits at most `_HOST_READ_OFF_LOOP_SECS` for the
executor, and an unanswered read is headroom unknown, so the start keeps waiting
for the next poll; it is never read on the loop and never taken as the reader's
fail-open -1; the fit is decided on the loop against the need recomputed after
the read), one such start at a time (`_dedicated_topup_lock`;
the one holding the turn does not count the ones queued behind it, which have
launched nothing), for at most `_DEDICATED_TOPUP_WAIT_SECS`; then it starts anyway
with a WARNING and a `dedicated_start_below_floor` SEL row (carrying the
read's `cause` and no `available_gb` when the last read did not answer). The
start clock resumes when the wait ends, a cancel included: the wait is added to
`_start_queue_wait_ms`, like any start-queue wait.

**What the floor guarantees, honestly.** Admission never takes the host below
the floor at the prices above, and the prices are projections, with one stated
exception: a nested start that shares its parent's runtime is checked with its
own price at 0 (*Memory waits* below), so it can take the host to
the floor less its shared price (the floor gives way by one shared start, not
by a fan-out). The floor is not
above the critical line (the floor is 2.0 and the line at least 2.0 at defaults, and posture counts equal as
critical), so a host admission has filled to the floor reads `critical`: cron
defers its firings and the adaptive controller cuts and pauses the MCP spawn
gate (never the subagent cap, [adaptive-concurrency.md](adaptive-concurrency.md))
until 4 GiB is free. Spawns do not read the posture (admission step 4), so the
floor alone decides them. It does not shed
running work: a settled child that runs builds or tests can still push the host
below it. And a start admitted shared whose runtime then dies may, after its
bounded wait, launch a dedicated process below the floor rather than fail.

**Accepted decision: starts are priced settled, not at peak.** The memory-sized
auto cap this floor replaced priced every slot at a whole-run figure up front (a
typical run, with the heaviest agent's p90 peak reserved once), so growth after
admission was bounded by the count. The floor prices
a start at what it settles at (learned, capped at
`_SETTLED_PROJECTION_CEILING_GB`), and the auto ceiling does not stand under
it, so a wave admitted at about 1-2 GB each that later runs builds can grow past
the floor, swap, or meet the OOM killer, and nothing lowers the count of
running agents in response. This is accepted, not measured: peak pricing is
what held a second chat's subagents behind the first chat's wave while memory
was free, and the RFC already records that a prediction from
the busiest agent's burst pins a host with 96 GB free at its fresh-start cap
([rfc-overload-resilience §5.2, Q11](../../request-for-change/rfc-overload-resilience.md#52-two-actuators-one-policy-object)).
What still answers growth: every later start re-reads live free memory, so
running children that grow make the next start wait; the spawn gate halves and
then pauses backend starts at the critical line; on macOS the kernel
memory-pressure hold vetoes starts at WARN. Memory pressure is deliberately not
an execution-cap cut: a cut stops nothing already running (both actuators only
shrink as work finishes), so it would throttle new starts the floor already
gates. An operator whose fan-outs
are build-heavy pins `agent.max_subagents` or raises
`agent.spawn_min_memory_gb`.

**Memory waits: event wake and the per-lane share.** A start the floor defers,
durable or not, is recorded from the deferral that BEGINS its wait until it
fits, starts or ends (`_memory_waits`, one `MemoryWait` per start;
`memory_wait_began` in the gate, `memory_wait_ended` when it fits and from
`_forget_pending_start`; `subagent_manager/admission/memory_wake.py`). The
record is process-local, like the pressure hold's clocks.

- **The gate audits every deferral it decides.** Each one writes
  the WARNING and the SEL row (`deferred_low_memory`; `deferred_lane_share`
  with cause `lane_share` and no figures for a share hold) and refreshes the
  record; a wait that ends because
  the start fits logs one INFO line with how long it waited. A fit pass is not
  a gate decision and audits nothing (below).
- **An event wake is a fit pass, and a fit pass that finds no room writes
  nothing.** A run reaching its terminal (`_run`'s `finally` after the session
  teardown, and the reap, for a run whose own `finally` never comes), a wait
  ending while a root start waits in another lane (it may be what the share
  held that start for; a wait ending frees no memory, so only the share can
  have moved, and a same-lane end wakes nothing) and each
  sampler tick call `wake_memory_waits`, which runs one `_fit_pass` (one at a
  time; a wake during one runs one more after it). The pass takes ONE host
  reading through the gate's own single-flight reader
  (`_host_memory_reading_off_loop`) and rebuilds each wait's bar from the
  current state the way the gate builds it (the floor, every start still owed
  but not in the reading, and the start's own charge, `MemoryWait.start_gb`).
  Oldest wait first, it brings forward a wait the reading clears, counting what
  the waits it already brought forward will charge (`price_gb`), unless the
  per-lane share would hold it. A wait that does not fit is LEFT PARKED: no
  store write, no `deferred` event, no depth frame, no audit row, so a host
  that stays short costs one reading per event. A reading with a cause
  (unanswered, an unreadable cgroup) brings nothing forward, as the gate would
  defer on it; an unmeasurable one (-1), or a floor turned off, brings every
  wait forward, as the gate admits then. Brought forward means: a window
  entry's `MEMORY_WAIT_UNTIL_KEY` is set to 0.0 (still a floor wait, so the
  pick leaves it to the gate) and its `_floor_waits` park is cut at now; a
  durable row is brought forward with `TaskStore.expedite` on the writer
  thread, which writes no event, and the pump runs once that has landed so the
  refill can take the row; the gate then decides it as always.
- **The admit wait stays as the backstop, and it is the one re-check that
  still writes.** A row re-checked when its deferral lapses and still short is
  re-parked through `store.defer`, which appends a `deferred` event, and its
  depth frame is re-published: one per `agent.admit_wait_secs`. That event is the park record the max wait measures (§
  Durable task queue, *A memory deferral has a max wait*): `task_events` is
  append-only and `deferred_longer_than` sums parked spans from it, so making
  the backstop write nothing needs a parked-since record in the store, a
  schema change this does not make. A restart drops the in-process record; a
  parked row is then re-checked at its lapse and its wait recorded again.
- **The sampler runs only while a start waits.** The first recorded wait arms
  it and the last one ending cancels it (`_arm_memory_sampler`,
  `_disarm_memory_sampler`). Every
  `MEMORY_SAMPLER_SECS` (5 s) it prunes records whose start no longer waits (a
  registered run; a restricted entry in neither the window nor dispatch; a
  durable row no longer `CLAIMABLE`, read on the writer thread), the backstop
  for an exit that raced the deferral, and runs a fit pass, so memory another
  program frees is seen within a tick. A warming row that settles (it owes no
  start price any more, so every waiting start's bar drops) is seen the same
  way: the pass rebuilds the bar from `_row_settled` each tick, so the reaper's
  RSS sweep needs no wake of its own, and a settle costs at most one tick.
- **The per-lane memory share** (`lane_share_holds`). With count
  caps gone, memory is the pool every chat's subagents share, so one chat's
  wave could still take every start that fits while another chat waited. While
  another lane has a recorded wait and runs fewer dedicated children than its
  share, a ROOT start of a lane already running at least its own share waits as
  a memory wait, whatever the host reads, and no reading is taken: the cause is
  `lane_share`, the SEL outcome `deferred_lane_share`, the label `low_memory`
  with no figures and `cause: lane_share`, the detail "waiting for its turn: subagents in another lane
  are waiting to start and this lane already runs its share
  (agent.lane_weights)" (`LANE_SHARE_DETAIL`). The chip words that label as
  "waiting for their turn", and the chat sidebar row as "Others go first"
  (its first word differs from "Waiting for free RAM", since a narrow sidebar
  cuts the label), never as a memory shortage. A start the share still holds when its
  wait reaches `agent.subagent_queue_max_wait_secs` ends as
  `LANE_SHARE_NEVER_STARTED` ("never started: waiting for its turn (...); retry
  once a running agent finishes") instead of `QUEUED_WAIT_EXPIRED_TEXT`: the
  deferral in force at that re-check decides (`queued_wait_expired_text`, read
  off the gate's detail for a start with no durable row and off the newest
  `deferred` event's `reason` for a durable one), so a start the share held
  until another lane's wait ended and the floor then held names memory. Neither the detail nor the SEL outcome names memory,
  since the host may have plenty free while the share holds, and the detail
  says lane, not chat, since one person's chats share a lane under Shared Crew
  and background jobs share the system lane. A lane's share is its `agent.lane_weights` weight's
  part of the dedicated children running across the contending lanes (a
  dedicated child running, `_holds_dedicated_runtime`, the same row predicate
  the macOS hold counts, or a recorded wait): with three equal lanes running 2,
  1 and 0, each share is 1, so both the lane at 2 and the lane at exactly 1
  are held while the third waits. The starved lane is below its share by
  construction and is never held, so the share decides which lane the memory
  goes to next and cannot deadlock: the held lane waits for the starved lane's
  wait to end (it starts, or reaches the max wait) or for its own children to
  end. A nested start is never held (its parent is a running tree of that
  lane, which frees its memory only once its children have run), nor is a
  claim re-entry. It applies whenever the floor is on, with or without an
  explicit `max_subagents`, and adds no count cap; the weighted round-robin
  still orders the pick. **Accepted trade-off:** the hold does not ask whether
  the starved lane's start could fit now. A held lane whose start would fit
  (a shared start, 2.65 GiB at defaults) can wait behind a starved lane whose
  start cannot (a dedicated one, 3.0 GiB) until memory frees, the starved wait
  ends, or its own max wait does (time held by the share counts toward it);
  that is what keeps a chat that fits small starts from taking every start
  while another chat waits. Why both halves stay:
  [RFC Q12](../../request-for-change/rfc-overload-resilience.md).
- **A nested child that shares its parent's runtime is admitted at ~0.**
  Children-first ordering does not free memory: a parent that
  yielded still holds its RSS. So a nested start whose `_sharing_plan` is shared
  is checked against the floor with its own price at 0, which lets it take the
  host down to the floor less its shared price, while its row still carries the
  shared price (`_start_price_gb`), so every later admission charges it until it
  settles. At defaults it is admitted at 2.0 GiB free, and a sibling arriving
  while it warms needs 2.65 GiB, so the floor gives way by one shared start, not
  by a fan-out. A dedicated nested child is priced at its dedicated price.

**macOS: the kernel memory-pressure hold.** The macOS reading of the floor has
a second input: the kernel's `kern.memorystatus_vm_pressure_level`, read fresh
on every check through `resource_status.read_memory_pressure_level()`
(`platform_compat.memory_pressure_level()`, a `sysctlbyname` on the cached libc
handle; it says once per process, at WARNING, when macOS cannot answer it). This
section is the one statement of the hold's rules; the code points here. The code is
`subagent_manager/admission/gate_pressure.py`, and new hold work goes there.

The hold applies (`_memory_pressure_hold`) while all of these are true:

- the floor is on (`spawn_min_memory_gb > 0`);
- the level is WARN or CRITICAL;
- a dedicated runtime of this gateway is running or warming
  (`_owns_dedicated_runtime`): a live row admitted at the dedicated price and
  not confirmed shared, or a claim admitted at the dedicated price
  (`_claim_prices`) and not registered yet. A row with no process does not
  count: one parked at the spawn approval (`_parked_at_spawn_approval`) or one
  approved and waiting for the pump to release it (`_start_release`). Neither
  do shared-priced starts: their end returns little memory, and counting them
  would hold a shared wave behind its own first member.

It keeps a start (`_memory_pressure_holds`) when, in addition:

- the start is a root (not nested, `taskq_parent_id_for` / `entry_is_child`);
  a child's parent is a live runtime of ours waiting on it, so holding the
  child would hold the parent on an episode only the child can end;
- it is not a claim re-entry (`_dispatch_now`), which already holds its slot;
- the start's own wait has not run out. A row's wait is clocked from the later
  of the first time it is held and its LANE's last root start
  (`_pressure_lane_started_at`). The lane is the parent session the row waits
  behind (`taskq.lanes.lane_key_for`, the lane the pump's weighted pick serves
  FIFO), not its `spawn_run` batch id: a root start in that lane is a row ahead
  of this one leaving the queue, whichever wave it came from, so a second wave
  or an unbatched spawn behind a draining wave is waiting its turn too. The
  stamp is written where a root start registers and where an approval-released
  root start is let go; a nested start skips the hold, so it is not progress,
  and another lane's starts never extend the row. Automation shares one lane:
  `lane_key_for` maps every cron, hook, heartbeat and background key, and the
  empty key, to `SYSTEM_LANE`, and the pump serves that lane as one FIFO
  queue, so one automation job's root start is progress for every automation
  row held behind it. That is accepted: those rows wait in that one queue, and
  a start in it is a row ahead of them leaving it. The bound so measures
  time with no root start in the row's lane: a
  lane draining slower than the bound keeps its rows waiting while it keeps
  starting, and a lane none of whose rows starts for the bound still ends what
  it holds. A lane holds a stamp only while it holds a row: each held row is
  counted in its lane (`_pressure_hold_lanes`, `_pressure_lane_held`), a start
  in a lane holding no row stamps nothing, and the lane's last held row
  leaving (`_forget_pressure_clock`, on every exit through
  `_forget_pending_start`, a floor wait taking over, or the prune below) drops
  its count and stamp, so the maps hold at most one entry per held row, keyed
  by the lane string that row already carries. The trade-off is deliberate: a
  row has no absolute ceiling while its lane keeps progressing (worst case
  about the rows ahead of it times the bound); what it is protected from is a
  lane that has stopped. Past `agent.subagent_queue_max_wait_secs` (read live off
  the manager at each check through `taskq_memory_wait_bound_secs`, the bound
  the store deferrals use; `0` is no bound) it never proceeds
  into the pressure it waited on: it is ended, never started
  (`MEMORY_PRESSURE_NEVER_STARTED`, which OPENS with its verdict because a
  surface grouping terminal runs would otherwise read it as a success; its row
  failed, its parent's depth recounted and the terminal record registered so a
  read by id answers the outcome rather than a 404; the run card headlines a
  wave whose every member ended this way as "N agents never started", and a
  settled wave where only some did as "M of N agents ran", matching
  the error's opening words through `NEVER_STARTED_PREFIX`, which lives in
  `website/src/lib/backendPhrases.json` because it is backend prose the UI
  matches rather than copy it renders; the error itself opens with the owner's
  wording, "never started: waiting for memory", and names both ways out, the
  level easing and a running agent finishing, which the card states whenever any member
  ended this way, as an inline `ErrorNotice` directly under the card's button
  (never inside it), counted ("1 never started — ...") and naming the panel's
  Retry failed control,
  so a mixed wave's "finished" header cannot hide it and the retry is not read
  as automatic. Each note names the reason its members ended with: the card
  tells this terminal from the low-memory expiry (`QUEUED_WAIT_EXPIRED_TEXT`)
  by `neverStartedPressurePrefix` in the same file, and the per-lane share's
  (`LANE_SHARE_NEVER_STARTED`, which opens "never started: waiting for its
  turn") by `neverStartedLaneSharePrefix`, and gives each its own
  counted note. The Subagents panel heads such a run "Never started", not
  "Error", and replaces the backend terminal (written for the parent agent,
  Slack and the CLI, none of which has the control) with a sentence naming the
  same reason and the Retry failed control; it still counts under Retry failed,
  which is the way out that sentence names. The wave digest the parent reads says the same after its tally,
  "K of the ❌ never started", counting members whose error opens with
  `NEVER_STARTED_MEMORY_PREFIX`, the opening words of both memory terminals; members whose error
  opens with the per-lane share's `NEVER_STARTED_LANE_SHARE_PREFIX` are counted on a line of
  their own that says to resubmit them "once a running agent finishes" (a refusal is not counted, since resubmitting it
  would only be refused again; a member the spent episode ended at once IS
  counted, so the line says to resubmit them "once memory eases", since a
  resubmit while that episode lasts is ended at once too), so the parent
  resubmits them rather than reading a finished wave), with a WARNING and
  a `never_started_memory_pressure` SEL row
  (`_pressure_hold_expired`) whose `expired_by` says which bound ended it:
  `wait` (its own wait ran out) or `episode` (the spent episode ended it at
  once, so `waited_secs` is near 0 and `episode_secs` carries the episode's
  length). An approval-released start past its bound ends the same way. The
  pump's pick only classifies an expired row (it is picked); the gate's
  re-check is what ends it and writes the record, so a row whose level eased
  in between starts with no "never started" audit. The first-hold clock
  survives a pause in the hold, such as our last runtime ending between two of
  a lane's starts, so a pause with no start in it does not restart the wait.
  The prune on such a pause drops a row's clock only by liveness: never for a
  row still in the window, nor for one whose lane started a root within
  `_PRESSURE_HOLD_PRUNE_FACTOR` times the bound (the key's default when the
  bound is lower or `0`), because a row waiting behind a moving lane can rightly
  outlive that window and re-stamping it would make its expiry audit
  (`waited_secs`, the WARNING) under-report the wait. Only a clock whose later
  of first hold and lane start is older than that, a row that left with no
  registration or refusal, is dropped, with its place in its lane.

**Foreign pressure with a runtime of ours alive, weighed.** The hold cannot
tell its own load from foreign load (a browser, a build). So with one
long-lived dedicated subagent of ours running (a `keep` conversation, say) on a
Mac held at WARN by other apps, every new root start waits, up to its bound,
even though ending our runtime might not end the episode. That is the chosen
side: a new runtime under WARN slows the whole machine, not just Kiro Crew, and
the per-row bound caps the wait at `agent.subagent_queue_max_wait_secs` (30
minutes by default),
after which the start is ended rather than launched into the pressure. A
chronic episode does not make every new start wait that long in turn: once the
hold has applied without a break for the same bound
(`_pressure_episode_since`, from the first read at which it applied; a read at
which it does not apply, because the level eased or nothing of ours runs, ends
the episode, and so does a gap between reads longer than
`_PRESSURE_EPISODE_MAX_GAP_SECS`, a break nobody observed), the episode is spent (`_pressure_episode_spent`, one WARNING) and
every start the hold would keep is ended at once, never started, until the hold
stops applying. The bound is live here too: a read under a bound the episode no
longer outlives (one raised past it, or `0`) un-spends it, so new starts are
held again rather than ended.
With no runtime of ours the hold never applies, so foreign pressure alone never
delays or ends a start. `spawn_min_memory_gb = 0` turns it off. The
shared-to-dedicated top-up is not a held start: it is an admitted run already
starting, so past its own bound it starts and says so
(`dedicated_start_under_memory_pressure`), as it does below the floor.

The floor's exit runs first: below the floor a start waits as `low_memory`
(deferred when it has a row, stamped in the window when it has none), and that
wins over this hold: such a start is not held, so it carries no pressure clock
and is never ended "never started". A clock an earlier hold started for it is
dropped when it goes back to waiting on the floor, and the pump's pick never
asks the hold about a stamped floor wait (`MEMORY_WAIT_UNTIL_KEY`): the gate
re-checks the floor first, so time spent below the floor never counts toward
the hold's bound. A durable row deferred on the floor keeps only `next_run_at`
in the store, so the manager remembers it (`_floor_deferred_ids`) and the
window refill stamps it as a floor wait; the mark is one-shot (the pick drops
it and a fresh floor defer sets it again) and process-local, like the hold's
clocks: a restart refills the row unmarked, as one this process never
checked. Spawns do not read the posture tier, so no posture verdict precedes
the hold. Agent validation runs before both, so an
unknown agent is refused `agent_not_found` instead of waiting.

The level is the kernel's own verdict, and it lags. A 16 GB Mac has read NORMAL
with 4.9 GB in the compressor and 4.8 of 6.0 GB of swap in use, so the level is
no measure of free memory and does not replace the figure. It is a backstop
beside the floor: when the kernel does say WARN, the host is short whatever the
page counters add up to. A start the floor priced shared is held too: it skips
the kiro-cli process but still launches a fresh copy of the agent's MCP servers
(~0.45-0.6 GiB with the default roster, see *Prices* above).

A held start waits like a capacity wait, not a store deferral. It joins the
in-memory window (`_queue`) exactly as a `concurrency_limit` row does, durable
or restricted alike, labelled `QUEUED_REASON_MEMORY_PRESSURE` with the
figure-free detail `MEMORY_PRESSURE_DETAIL`, and the pump's pick passes over
held roots (`pick_window_index(root_held=...)`) the way the child reserve does.
Every slot release and pump pass re-checks it, and while the hold applies one
timer (`_pressure_recheck_handle`, cancelled at shutdown) pumps every
`MEMORY_PRESSURE_RECHECK_SECS`, so a level that eases with nothing finishing is
noticed. The label is the binding reason: a start the hold keeps is labelled
`memory_pressure` even when a full cap or the stagger would also have queued
it. A row first held at the
pump's pick (queued earlier for capacity) is relabelled there. When the hold
stops applying, a parent still labelled `memory_pressure` is relabelled
`concurrency_limit`. Because the row never leaves the window
machinery, its crew-log pin, its parent's teardown and the continuation checks
see it as they see any capacity wait. The same rule is re-checked where a start
could otherwise pass it later: an approval-released start
(`_release_admitted_start_impl`, so an approval answered after the hold began
waits too; it is decided per entry, so a held root is passed over rather than
blocking the nested starts released behind it) and a shared start turning
dedicated (`_ensure_dedicated_start_priced`, under that wait's own
`_DEDICATED_TOPUP_WAIT_SECS` bound).

What a held start reports: `deferred_memory_pressure` in SEL on its first hold
(with the floor's `available_gb`, null when that figure was unreadable, and
absent when the hold was decided at the pump, which reads none), no GB figures in its
label, detail or event (the figure cleared the floor, so any "N GB free, needs
M GB" pair would contradict the verdict), and WARNING once per level
(`_pressure_hold_level`), DEBUG for every later row. When the hold stops
applying, the WARNING latch resets, so the next episode warns again; each row
keeps its wait clock (see the bound above) unless it is older than the prune
age (`_PRESSURE_HOLD_PRUNE_FACTOR` times the bound).

An unreadable figure on macOS is reported like Linux's: a WARNING and a
`memory_check_unavailable` SEL row, and the start proceeds on the fail-open
contract.

The level never rewrites the figure and never moves the posture, which stays
figure-based. It is reported beside them: `summary_lines` (the
`resource_status` tool) and the diagnostics bundle. It decides the advice, never
a gate: the tool's guidance, the `[RESOURCES]` context line and the memory bell
notes follow it instead of the figure
([resource-protection](../../architecture/resource-protection.md), "On macOS the
advice follows the kernel's pressure level"). The eager-spawn admission (`chat_turn.prewarm_allowance._pressure_hold_blocks_prewarm`)
admits no new speculative pre-warm while the hold applies, and leaves the idle
ones already live to the host bands; the re-probe after a
pre-warm registered does not read it. The cron, runner and adaptive-controller
gates do not act on the level (the probe they share reports it).

The adaptive growth bound is the user's ceiling itself (`user_max_concurrent`),
with no static host prediction under it: the controller climbs on live pressure
signals and this spawn-time reservation queues what the host cannot absorb yet.
Auto-sizing's startup formula still sizes the AUTO ceiling from memory. See
[adaptive-concurrency](adaptive-concurrency.md#growth-ceiling-the-users-pin-judged-live).

## APIs

### `SubagentManager.__init__(sessions, ctx_builder, on_done, max_concurrent, ...)`

The four leading parameters are shown; the constructor takes further keyword
parameters (turn limit, timeouts, callbacks, the approval hooks).

- `sessions: SessionManager` — provides isolated LLM sessions
- `ctx_builder: ContextBuilder` — builds context with memory/skills/hooks
- `on_done: AnnounceCallback | None` — called with `SubagentInfo` when done
- `max_concurrent: int` — capacity limit (default 3)

The constructor also registers the manager on the process config watcher
(`live.watch_object(self, *self.LIVE_CONFIG_PATHS, name="SubagentManager")`, kept
on `self._config_sub`; the watcher holds the owner weakly, so a discarded manager
drops out on its own). The prefixes ARE the watched-path list, so the dispatcher
filters an unrelated `agent.*` write rather than the applier re-deriving on it.

### `reconfigure(cfg)` / `apply_limits(cfg, *, max_concurrent=None)` — live config

`reconfigure` is the watcher's entry point and is `async`: resolving the auto cap
checks that host memory is readable, which is filesystem I/O, so it is resolved
off the loop and handed to the synchronous `apply_limits`, which does the whole
apply.

Every limit the constructor copies out of `config.json` is a LIVE value: a
reload that touches any path in `SubagentManager.LIVE_CONFIG_PATHS` re-derives
ALL of them from the new config, whichever writer produced it (dashboard,
`kirocrew config set`, `$EDITOR`). No gateway restart is needed for:

| Config path | Manager field | Normalization (same as the constructor) |
|---|---|---|
| `agent.max_subagents`, `agent.subagent_auto_max`, `agent.spawn_min_memory_gb`, `agent.subagent_mem_buffer_pct`, `agent.subagent_cost_gb`, `session.pool_size`, and the three paths the sharing decision reads (`agent.acp_backend`, `agent.chat_runtime_sharing_harnesses`, `dashboard.feature_previews`) (`SIZING_CONFIG_PATHS`) | `_user_max_concurrent` (and `_max_concurrent` re-clamped) | `resolve_max_subagents(cfg)` — explicit pin (floored at 3) or the `subagent_auto_max` auto ceiling; `_sizing_fields` carries the sharing verdict (`limits_off.unless_unshared`), so a live switch to or from a gateway whose chats share moves the cap (64 and 32) with no restart. `subagent_mem_buffer_pct`, `subagent_cost_gb` and `pool_size` size the cap only while `spawn_min_memory_gb <= 0` disables the floor (the auto cap is then `compute_memory_sized_parallel_cap`), but all are watched so a reload that turns the floor off or on, or moves a memory term under a disabled floor, re-resolves the cap; a reload that moves none of them keeps the cap without a memory probe |
| `agent.subagent_timeout_secs` | `_default_timeout` | `0` is no deadline (`_TIMEOUT_SECS`) |
| `agent.subagent_max_credits` | `_default_max_credits` | floored at `0.0`; 0 is off |
| `agent.subagent_stall_idle_secs` | `_stall_idle_secs` | `0` keeps `_STALL_IDLE_SECS` |
| `agent.subagent_spawn_stagger_secs` | `_spawn_stagger_secs` | floored at `0.0` |
| `agent.subagent_result_ttl_secs` | `_result_ttl_secs` | `int` |
| `agent.subagent_queue_max_wait_secs` | `_subagent_queue_max_wait_secs` | `max(0, int)` |
| `agent.completion_keep`, `agent.completion_keep_chars` | `_completion_keep`, `_completion_keep_chars` | via `update_completion_keep` |
| `agent.approval_mode` | `_global_approval_mode` | the parentless spawn's fallback policy; every channel dispatcher reads the same setting at its next turn |

The applier (`reconfigure`) resolves the cap with `asyncio.to_thread` because the
readability check reads `/proc/meminfo` / cgroup files, then calls
`apply_limits(cfg, max_concurrent=cap)`; a direct `apply_limits(cfg)` resolves
the cap inline. A resolution failure keeps the current cap and logs at WARNING.

Every consumer reads the manager attribute at the point of use — the admission
gate (`_should_stagger_queue_impl`, `_drain_queue_impl`), the run timeout
(read once when a run starts executing and captured on
`SubagentInfo.timeout_secs`, which `asyncio.wait_for` and the reaper both
enforce, so a reload applies to the next run), the reaper's TTL prune
(`_result_ttl_secs`) and stall detector (`_stall_idle_secs`), the parentless
approval policy — so the assignment is the whole apply. Cap-change
invariants:

- **Raising the cap admits queued spawns.** `apply_limits` calls
  `_notify_cap_raised()` when the new cap exceeds the old one; it drains a
  non-empty queue through the pump, which re-checks the gate and honours the
  stagger interval, so freed capacity fills one start per
  `subagent_spawn_stagger_secs` (default `0.25`), never in a burst. The interval
  decides fill RATE, not concurrency: a cap of N fills in N x
  `subagent_spawn_stagger_secs`, so the stagger is never the bound on how many
  run. It is a smoothing interval and not the memory guard — every spawn
  still has to leave `spawn_min_memory_gb` free after its start and clear the host budget, and the adaptive
  controller cuts the cap on corroborated pressure. Raise it on a host (or
  against a provider) where overlapping cold starts, not the cap, are the
  bottleneck.
- **A raise also reaches the gate that is not this manager's.** The same
  `_notify_cap_raised()` rings `set_cap_raise_listener`'s hook — the runner lane
  (TaskRunner steps, workflow `ctx.agent()` calls), which is bounded by
  `_max_concurrent` but keeps its own waiters. It reads the cap live, so it
  always SEES a raise, but a waiter parked while the cap was `0` holds no slot
  and no release of its own will ever wake it: the raise is its only edge, and
  an empty subagent queue must not suppress it. `_notify_cap_raised` therefore
  runs on the event loop, never from a worker thread — the lane resolves
  futures. Details: [taskq.md](taskq.md) § Runner adapters.
- **A resume is not a start.** A `_resume_id` window entry (a live run whose
  wait ended) is granted before the stagger check and does not bump
  `_last_spawn_ts`: the run is already resident, so there is no process burst
  to smooth, and an in-place recovery does not pay the stagger interval.
- **A shared start is not a process launch.** The gate reads the run's own
  sharing plan (`_sharing_plan`) once, whatever the memory floor, and a start
  it predicts will put its session on its parent's running runtime is not held
  by the stagger (`_should_stagger_queue(now, shared=True)`) and does not stamp
  `_last_spawn_ts`, at registration, at a `ClaimPoint` reservation or at an
  approval release (`SubagentInfo._admitted_shared`). A wave of shared children
  is admitted at once, a dedicated start after it is spaced from the last
  dedicated start only, and dedicated starts stay one per interval; an approval
  release the pressure hold passes on from a shared head to a dedicated entry
  still waits the interval. The running cap, the in-startup bound and the
  session-start gate still meter the shared ones: `_in_startup` counts a shared
  start before `_exec_started` once it is handed to its run
  (`_startup_before_exec`, set at registration or at its approval release), never
  while it is parked at, or waiting for release from, the approval prompt. On a KAS parent the plan counts siblings admitted shared but
  not yet placed (`_kas_shared_places_left(admitted=True)`), and claims admitted
  shared but not yet registered (`_shared_claims`, which the claim re-entry also
  reads back instead of re-planning), so a burst past
  `KAS_SHARED_CHILDREN_PER_PARENT` is planned, priced and spaced as the dedicated
  starts it becomes; the run clears `_admitted_shared` once it has placed itself.
  shortcut: rows already in the queue drain one per interval through the pump
  whatever their placement; skip that for shared rows if a capacity-bound shared
  backlog is ever measured slow. Pinned by `TestSharedStartsSkipTheStagger`.
- **The in-startup population is bounded separately from both the cap and the
  stagger.** The cap bounds how many RUN, the stagger bounds the RATE of
  starts, and neither bounds how many admitted agents are still STARTING:
  one start was admitted per interval however long each took, so under slow
  starts (a dedicated process per `model` / `reasoning_effort` override, a
  queue at the `SessionStartGate`, a throttled handshake) a wide fan-out piled
  dozens of agents into startup at once and the fixed 120s startup watchdog
  reaped healthy ones as `Failed to start within 120s` (measured ~50% loss on a
  120-item wave against ~2% at 24-45). `_should_stagger_queue_impl` therefore
  has a third clause: `_startup_population() >= _startup_cap()` queues the
  spawn like a full cap does, and `_drain_queue_sync_impl` holds its pick under
  the same test (after the resume grants -- a resume is not a start). The
  population is `_in_startup`: `_exec_started` set, `turns == 0`, no `_pid`,
  no `_first_stream_started`, not done or reaping -- the watchdog's own shape
  -- plus `_startup_reservations` (a `ClaimPoint` reserved but not yet
  re-entered and registered, whose re-entry skips this gate). An agent parked
  at the spawn-approval prompt is NOT counted: it starts nothing, and counting
  it would let N unanswered prompts stall every spawn on the host (pinned by
  `test_ignored_prompts_do_not_block_an_unrelated_auto_approved_spawn`). Its
  RELEASE is what is bounded: `tool_approval:bulk_trust` / `bulk_yolo` resolves
  every pending prompt in one pass, so `_spawn_with_approval` does not go
  straight to `_run` -- it awaits `_admit_released_start`, which appends a
  resident entry (`_resume_id` + `_startup_release` + the waiter's info, so
  every unstarted-spawn scan already leaves it alone) to the EXISTING queue
  and waits on `info._start_release`. The pump's first phase
  (`_release_admitted_start`, before the capacity check because the run
  already holds its slot, before the resume grants because it is older) meters
  ONE released start per pass under the same stagger and
  `_startup_population() >= _startup_cap()` test a fresh spawn faces, stamps
  `_last_spawn_ts`, wakes the waiter, and re-arms at the stagger boundary. It
  answers `"released"`, `"held"` or `""` (none waiting), and the pass continues
  on every answer: a resume waits on a lane slot, never on the startup bound or
  the stagger, so the resume grants run whether a start was released or is
  being held (pinned by `test_a_held_release_does_not_starve_a_queued_resume`);
  the fresh-spawn pick applies the same two checks itself, so a hold here holds
  it too. `_admit_released_start` answers `"admitted"`, `"admission_closed"`
  or `"ended"`, and `_spawn_with_approval` treats each for what it is: an
  admitted start is recorded as spawned (`_log_spawned`, at admission and never earlier -- a start
  refused or ended while waiting is never counted) and run; a start whose
  prompt resolves while gateway admission is closed is refused at release
  (`spawn rejected: the gateway closed admission ...`, `rejected` /
  `admission_closed` audited, parent announced) -- the same guard every
  registration in the admission package sits behind; a start ended by a user
  stop or a reap while it waited writes nothing, since `_force_reap` owns that
  record (a stop is neutral, a reap names the interrupted wait) and its
  announce -- such a start was never recorded, so it has no agent folder and
  (like a declined prompt, or an unapproved spawn across a restart) no orphan
  entry, and its tombstone
  follows the run's own memory mode (`_write_tombstone`), so a non-persistent
  one leaves nothing on disk (pinned by
  `test_a_temporary_start_reaped_while_waiting_leaves_nothing_on_disk`); a stop or reap while waiting wakes it with False and drops
  the entry, and a slow self-re-arming re-pump (`_RELEASE_REPUMP_SECS`) backs
  the edge-driven wake. Pinned by
  `test_bulk_approval_cannot_release_more_than_the_startup_cap` and
  `test_a_released_start_that_is_stopped_while_waiting_never_runs`, both
  driving `spawn()` through the real `_spawn_with_approval`. The watchdog
  (`_is_startup_stalled`) stays blind to a parked or released-waiting agent: a
  human prompt has no deadline. The bound is `_startup_cap()` =
  `2 × session_start_concurrency` (`_STARTUP_CAP_GATE_ROUNDS` rounds of the
  gate's width) clamped to `[1, _max_concurrent]` -- so `1`, not `0`, at a cap
  of `0`. With `session_start_concurrency = "auto"` the width `_startup_cap`
  reads is an in-memory read of the gateway's one cached host sizing
  (`session_start_sizing.cached_session_start_concurrency`, taken in a worker
  thread after the socket binds), and the floor `2` until that reading exists;
  it never probes the host on the event loop. It is tied to the GATE and not to the cap because the gate is the
  one resource every start in startup contends for: `session/new` runs under
  `G` permits, so at most `G` starts progress at once and every other admitted
  start is a spawned process or a claimed slot holding a place in the gate's
  queue. That queue time is not charged to the startup deadline (the watchdog's
  clock pauses at queue entry, `_gate_wait_mark`, and resumes at acquisition,
  `_gate_exit_reset`), so the queue's length alone reaps nothing -- what bounds a
  start parked there is the paused total's own cap, `_START_QUEUE_MAX_SECS`,
  below any `subagent_timeout_secs` an operator sets, and the only bound when it is 0,
  so a saturated start ends with a terminal that names the queues rather than its
  turn deadline (a run whose positive `subagent_timeout_secs` is at or under the cap
  ends on its turn deadline first); the bound decides
  how much of the running cap may sit in startup contending for `G` permits.
  `2G` is the smallest value that never idles the gate (one round holding, one
  admitted to take over) and admitting more buys no starts -- the gate serves
  `G` per round however many queue -- only a longer queue of idle admitted
  starts. A cap-derived term (`ceil(cap / 4)`, say) would admit 16 into startup
  at cap 64 against a 2-permit gate -- seven rounds queued for two permits --
  which is why the bound is gate-tied and never cap-tied. There is deliberately
  no config key: `2G` is both floor and ceiling of the useful range (below
  idles the gate, above adds only idle admitted starts), so an override could
  only make it worse, and `agent.session_start_concurrency`
  is already the operator's lever -- the bound tracks it, a saved change
  included (`apply_limits` adopts it, and a wider bound pumps the queue). No second queue and
  no timer: a held
  drain arms nothing, because every edge that frees a startup slot already pumps --
  `_note_startup_progress` at the runtime PID record (`_run_inner` on the
  dedicated path, `_bind_shared_handle` on the shared one) and at the first
  answer on the run's own session (`_leave_startup`), and the slot-release drain on every terminal, including the
  watchdog's reap of a wedged start, so a wedged population cannot hold the
  queue past its reap. Pinned by `test_subagent_startup_pressure.py`.
- **Lowering the cap cancels nothing.** In-flight runs keep going; the gate
  simply admits no new spawn until `_running_count` drains below the new cap on
  its own.

The advisory figure the `spawn_run` tool description advertises
(`mcp_tools/spawn_parts/schemas.py::schemas`) prefers the execution cap IN FORCE
(`resource_status.adaptive_exec_cap`, the in-process controller registry) and
falls back to `resolve_max_subagents(KiroCrewConfig.load())`, re-resolved on
each tool listing and LABELLED as a ceiling, so the advertised and enforced
numbers agree after a write and a ceiling is never presented as the live cap.
The registry read is the only live path here: `schemas()` also runs on the
gateway's own discovery cycle, where a loopback request would dial the gateway
from inside the gateway. In a tool server the registry is empty, so the model
sees the labelled ceiling and is pointed at `resource_status` for the live cap.

### `resource_status`: the caller's own memory

`resource_status` also prints how much memory is the CALLER's: its own runtime,
its sub-agents' shared runtime (`subagent_runtime_row_key`), and the live runs it
started as one total. `mcp_tools/spawn_parts/session_memory.py` resolves the caller
through `require_strict_session_key` and reads `GET /api/spawn/session-memory`
(`dashboard/handlers/session_memory_scope.py`) with that key. The route answers only
an internal caller whose `X-Session-Key` `member_request_scope` attests, and only
about that session; a dashboard owner gets 403 and is pointed at
`/api/sessions/memory`. Run ownership is `_run_belongs_to_caller`, the rule the spawn
control routes apply; a continued run is found by its `session_key`. The answer
holds counts, sizes and a `shared` flag only (`rss_mb`, `procs`, `mcp`, `shared`,
and for runs `count`, `unsampled`, `shared`): no session key, title, agent, task
text, run id or pid, and no other session's figures or host totals, with one
exception: a conductor's own workers. For a caller that holds a work-ledger board,
`caller_worker_rows` adds a `workers` list, one row per open item on that board
whose worker's binding file names that board and item (`read_binding`), keyed by the
caller's own `item_id` and carrying `rss_mb`, `procs`, `test_mb` (the largest
test-runner tree, on Linux from one `/proc` child map that the call reads once
for all its rows, else `null`), `turn`
(`busy`/`idle`) and `volume_free_pct` of the worker's working directory. A session
bound to another board is never listed, a remote item is skipped, and a shared
runtime withholds `procs` and `test_mb` as above
(`docs/request-for-change/rfc-host-memory-guard.md` §5.3). On a runtime
shared with other sessions only the caller's size share is sent; the runtime-wide
process and MCP counts, and the number of co-tenants, are withheld. A run not yet
measured reads as unmeasured, never 0. The route runs its own
`SessionMemorySampler` without `get_slot`, so titles are never resolved and the
Sessions panel's history and CPU baselines are untouched; one sample is reused by
every caller for `_SAMPLE_REUSE_SECS`, behind a lock. The caller check and the sample
run on the route's own two-worker `mc-memscope` pool (`dashboard/memory_scope_pool.py`,
built off the event loop on first use), not on `subprocess_executor` or the default executor: `resource_status` waits 8 s, and
on a busy host spawns and teardowns hold those pools' workers for longer. The `workers`
rows stay on the default executor, so a worker project on a stalled mount cannot take
the route's workers from every caller, and the route waits at most
`_WORKER_ROWS_SECS` (4 s) for them: rows not read by then are left out of that answer,
which carries `workers_unread_secs`, and the block prints `Your workers: not shown, the
read took longer than 4 s` in their place. Any failure prints one
`unavailable` line and the rest of `resource_status` still answers. Pinned by
`test_session_memory_scope.py` and, for the `workers` rows, `test_host_posture_wake.py`.

### `set_effective_cap(cap | None) -> int` — the adaptive-controller seam

The resolved user cap is a **ceiling**, not the live value. Two fields:
`_user_max_concurrent` is what `apply_limits` writes (the pin or the
`subagent_auto_max` auto ceiling); `_adaptive_cap` is what the adaptive concurrency controller
([`adaptive-concurrency.md`](adaptive-concurrency.md)) writes through
`set_effective_cap`. `_max_concurrent` -- the attribute every admission read
site consults -- is always `min(_user_max_concurrent, _adaptive_cap)` (or the
user cap alone when no bound is set). The two writers never touch each other's
field: a config raise cannot lift the adaptive bound, a config cut below the
bound clamps it, and the controller never writes `config.json`. `None` removes
the bound; `0` admits nothing new (in-flight runs finish; nothing is cancelled)
-- the controller does not write it, because its execution cap has no pause.
A raise goes through the same `_notify_cap_raised` a config raise uses: the
staggered queue drain, plus the runner lane's `pump()` (see the cap-change
invariants above). Neither raise site grants past the new cap.
`reconfigure`'s "sizing unchanged" path re-applies `_user_max_concurrent`, not
`_max_concurrent`, so a reload can never shrink the ceiling to the bound.
`user_max_concurrent` exposes the ceiling; `max_concurrent` stays the effective
value the gate enforces and the dashboard's capacity error reports. A fresh
gateway's controller applies the ceiling itself (`agent.adaptive_initial` is
inert) and cuts beneath it only on failing work.

### `spawn(task, parent_session_key="") -> SubagentInfo | None`
Spawns a background agent. Accepted running or queued work returns a stable
`SubagentInfo`; a legacy in-memory capacity refusal can return `None`. Uses atomic
`_running_count` to prevent race conditions. `parent_session_key` tracks the
originating session for completion injection.

The spawn gate is `_GateMixin` in `subagent_manager/admission/gate.py`, which holds
`spawn_impl` and binds its other members by name from four sibling owners:
`gate_execution.py` (`resolve_spawn_execution`, the execution a spawn runs under),
`gate_memory_read.py` (`floor_verdict`: whether the floor is off for a start, the
per-lane memory share, and the host reading, or the `MemoryReadPoint` that takes it
off the loop), `gate_pressure.py` (the macOS kernel memory-pressure hold) and
`gate_reporting.py`
(the done-callback announce, the crew-log pin and entries of a dispatch, a start
and a spawn approval prompt, and a first-pass spawn's origin pins). Each owner's member is a module-level function taking
`self`, so its `__qualname__` is the bare function name and its `__module__` the
owner; nothing reads either. New work for one of those concerns goes to its owner.

Admission order (`subagent_manager/admission/gate.py::spawn_impl`):
1. Policy refusals that leave no durable trace: empty task, memory identity,
   `cwd` outside `subagent_cwd_allowed_roots`, spawn governance, and the parent
   agent spec's `toolsSettings.subagent.availableAgents` (see § Parent agent
   spec allowlist below), and the lineage depth cap. `SubagentInfo.depth` is 1
   for a child of a root session and its parent's depth + 1 for a child of a
   sub-agent; the parent is the run the parent session key names plus every
   running continuation of it, which runs on that run's `conversation_key`
   (a finished continuation's lingering record is not counted). A depth carried in through `_depth` (the queued row's
   params, a retry of a failed run, a continuation's live or `state.json`
   depth) can only raise it, so a run whose parent's record is gone keeps its
   place. A child past `agent.subagent_max_depth` (default 4, range 1-10, read
   live at the gate through `run_limits._max_spawn_depth`; `_MAX_SPAWN_DEPTH` is
   only its fallback when no config watcher runs) is refused with SEL outcome
   `rejected_depth_cap`, and the refusal text names the key.
2. For persistent work, **persist** the row in the task store (write-before-ack; see § Durable task
   queue). A store write failure is a refusal with
   `error_code="task_store_unavailable"`; the id is never handed out as accepted.
3. Agent name validation (a failure marks the row `failed`, refused
   `agent_not_found` before any wait). The event-loop callers (`spawn_async`
   and the coroutine pump's dispatch) take both agent-directory scans, app
   ownership and `_validate_agent`, on a worker thread and hand the gate the
   answer (`AgentCheck`, keyed by the agent, the cwd it runs in and the app the
   gate settles on, the captured execution's app winning over the caller's); a
   synchronous caller validates inline. The memory read's re-entry
   (`MemoryReadPoint`) is handed the same answer.
4. Memory floor (`spawn_min_memory_gb`, what must remain after the start's
   price; see *Memory guard*): with a persistent row, **defer** (row stays
   `queued`, `next_run_at = now + admit_wait_secs`, pump wake-up armed, caller
   gets a `queued` id); without one, **queue** in the in-memory window, not
   eligible until the same admit wait passes. Either is re-checked sooner on a
   memory wake, and a root start the per-lane memory share holds waits the same
   way (*Memory waits: event wake and the per-lane share*). The memory posture tier
   (`resource_critical_gb`, `cached_admission_check`) is NOT consulted for
   spawns: the floor equals it at defaults, so a host admission has filled to
   the floor would read `critical` and hold every start at the line the floor
   guarantees. Cron still defers its firings on posture (`agent.admission_gate`).
5. Capacity / stagger gate, with the child reserve and the macOS kernel
   memory-pressure hold (see *Memory guard*): queue (persistent window/store-only
   or restricted memory-only) or proceed. A start already waiting on the floor
   (step 4, `low_memory`) is not also held: the floor's verdict outranks the
   kernel's, and that wait carries no pressure clock. Then the **atomic
   claim** for persistent work (`admitted`, generation++). A row cancelled while it waited fails the
   claim here and is never started. Every claim the store took then checks the
   loop for a stop recorded while the claim was in flight
   (`_stopped_while_claimed`: a stopped or ended `_agents` record, which is what a
   queued-stop report installs) and, finding none, takes the start in the store:
   one compare-and-set `admitted -> starting` fenced on the claim's generation
   (`taskq_claim_start`, awaited on the writer thread). The store decides whether
   the claimer still owns the row: a cancel that committed first, by any path,
   bumped the generation and the write is refused; a cancel that commits later
   finds a `starting` row no unstarted-row cancel accepts. Either check refuses
   the start, so a row cancelled between the claim and the registration ends
   stopped and never starts, and no cancel lands on a row a run registers over.
   A generation-0 claim of a row the store never saw has no row to move and
   skips the write
   (`test_taskq_claim_start.py::test_a_claim_of_a_row_the_store_never_saw_still_starts`).
   Nothing awaits between the taken start and registration; while the start is
   in flight and until the row is registered or refused, `_starting_claims`
   holds its answer, which a single `cancel` of a `starting` row with no record
   joins before reaping the run. If the start write is
   unavailable, `_retained_claims` keeps the admitted generation and its reserved
   slot, and the next pump settlement pass retries it before ordinary refill.
   Registration consumes the reservation; a durable refusal releases it. Every
   taken start the claimer does not register -- a re-entry that raises before it
   registers (the exception still propagates; one that raises after registering
   keeps its live run and slot), a re-entry that returns without registering
   (gateway admission closed meanwhile), or a claimer cancelled while it awaits
   the shielded start write -- is released by one generation-fenced `starting ->
   retry_wait` write (`_release_taken_start`), so the accepted row is claimable
   again on the next pump pass
   (`test_taskq_claim_start.py::test_a_reentry_refused_by_closed_admission_releases_the_start_to_retry_wait`,
   `test_taskq_claim_start.py::test_a_release_queued_behind_another_writer_job_survives_the_claimers_cancel`,
   `test_overload_integration_glue_spawn_queue.py::test_a_raise_inside_reenter_releases_the_reservation`).
   The release write is shielded from the claimer's cancel and its outcome is
   accounted for before cancellation propagates.
   If that release is unavailable, the claim keeps its generation and reserved
   slot in `_retained_claims`, just like a start-write outage. The retry's start
   write is idempotent for the claim's own `starting` row (same generation and
   this store's lease), so the retry registers or releases without reserving a
   second slot. A retained claim's `starting` row has no run and no claimer in
   flight, so a single `cancel` or Stop all stops it like a retained `admitted`
   row, and the retry then meets the stop's record and is refused. A cancelled claimer retains only while the manager is not
   shutting down and still propagates its cancellation; shutdown leaves the
   logged row to the boot reconcile.
6. Register, take the slot, `starting`; then the approval branch below.

**Every wait is labelled with the verdict that caused it.** Steps 4 and 5 set
`SubagentInfo.queued_reason` on the `queued` record they return — one of the
kinds defined in the leaf module `kiro_crew.subagent_wait_reasons` (re-exported by
`kiro_crew.subagent`; the channel command layer reads them from the leaf so it never
imports `kiro_crew.subagent` at runtime): `QUEUED_REASON_LOW_MEMORY` (step 4,
with `queued_reason_detail` = the gate's own sentence, the same text the task
store's `deferred` event records), `QUEUED_REASON_MEMORY_PRESSURE` (step 5 while
the kernel pressure hold keeps the start, with its figure-free detail),
or `QUEUED_REASON_CONCURRENCY_LIMIT` (step 5 otherwise: a taken slot or the
stagger tick). There is no pause kind: the
adaptive controller never takes the execution cap to 0, so a cap of 0 a caller
pinned is an ordinary capacity wait; cron never used the kind. The label is a report of a decision already
made; no gate reads it back. Two consumers:

- The advisory `subagent_queued` lifecycle event (`_emit_queue_depth`) carries
  `reason` and, for the low-memory kind, `available_gb` /
  `required_gb` beside `queued`; the memory-pressure kind carries no figures.
  A low-memory wait on an unreadable cgroup usage file carries
  `cause: cgroup_usage_unreadable` and no `available_gb` (the 0 that usage
  contributes is not an amount), and the chip says free memory is unknown.
  A low-memory wait on a host read that did not answer carries
  `cause: host_read_unanswered` and no `available_gb` (nothing was read),
  and the chip says the free-memory check did not answer and will run
  again, never that memory is short. A wait the lane share holds carries no
  cause, and the chip keeps the figure-less sentence.
  Both memory kinds also carry `max_wait_secs`, the live
  `agent.subagent_queue_max_wait_secs` read as the frame is published
  through `taskq_memory_wait_bound_secs` (the reader the sweep and the
  pressure hold use; `0` is no bound). The chip states it as how long
  memory may stay short before the rows never start (a total,
  not a countdown: the bound is counted as parked time, and the pressure
  hold restarts it whenever the lane starts something). At `0` the chip
  says they wait with no time limit; with the field absent it says neither.
  The label is remembered per parent (`_queue_wait`) so the drain's,
  the claim path's, the cancel paths' and the terminal reports' requests —
  which carry no verdict of their own — keep it. A frame at depth 0 is the
  bare `{"queued": 0}`, and a 0 read no request overlapped forgets the label,
  whether or not that read sends a frame.
  A 0 read that a request overlapped (published once the withhold cap passes)
  keeps it: that request may be the verdict which wrote the label, for a row
  the read predates, and the burst's next read answers it.
  The count is pushed, not polled, and the client otherwise resets it only from
  a reconnect's snapshot, so the authoritative depth is re-published whether or
  not it changed at every point a wave settles: every terminal report of a
  run that started, every queued-stop report (the record of a waiting row
  stopped before it started, whichever path removed the row — so that
  terminal adds no request of its own), every granted resume (`_resume_publish`:
  the resume entry was never counted, but the wait that ended — a dependency, a
  permission answer, an input — has no terminal of its own), and every
  `cancel_for_parent` (Stop all) that stopped nothing. A
  frame the client missed or received out of order therefore cannot leave "N
  waiting to start" on the card once the wave has settled.
  **The emit is coalesced per parent into a burst.** At most one read is in
  flight for a parent; a request while one is marks the burst to read again
  instead of reading itself. A read answers every request made before it
  started: it is queued on the store's writer thread behind every write those
  requests followed (a posted write is queued by the call that posts it,
  `_post_store_write` → `TaskStore.post`, not by a task that runs later), and
  it takes the window and the exclusion set as they stand then. A read a
  request overlapped is therefore not published, and the burst reads again —
  unless it has withheld frames for `_QUEUE_DEPTH_MAX_WITHHOLD_SECS`, when it
  publishes the read and then reads again. A request while a frame is being
  sent is answered the same way. The last frame of a burst is always read after
  its last request; intermediate frames are withheld by design. Stop all therefore
  costs about one frame however many rows it stops; a
  teardown and the pump ask one row at a time and can cost a frame per row. A
  start the drain popped asks when it is popped and marked dispatching (which
  already leaves it out) and again at its registration, so a pop read the store
  could not answer is corrected by the start itself, not by the delayed
  re-read. A frame's `batch_id` is the wave's when every request it answers named
  the same one, and empty when they named several; its count is parent-wide
  either way.
  **The count is unstarted spawns only:** window entries that are not a
  resident run's resume entry (`entry_is_resident_resume`; an
  approval-released `_startup_release` start still counts) plus the store's
  waiting rows outside the window (claimable rows and `admitted` ones no run is
  registered for, such as a claim retained across an outage: the same
  "accepted, no run yet" definition as `taskq_overflow`), less a row the pump
  has popped and not yet claimed (`taskq_chip_excluded_ids`, the refill's never-claim set with one
  part narrowed). A row a `spawn_async` caller is still admitting is left out
  until the gate has queued it (`_admitting_waiting`, marked by that call as
  the gate returns the queued record and before it awaits anything): the
  refill must never claim it, but once it is deferred or behind the cap it is
  waiting, and its own labelled request counts it. A `recovering` row is not
  counted either, on disk (`count_pending(include_recovering=False)`) or
  hydrated into the window (`WINDOW_ENTRY_RECOVERING`, set from the row's
  state; it is also `spawn`'s keyword, so a gate that re-queues the drained,
  still-unclaimed row puts the mark back on the entry it appends, pinned by
  `test_a_restart_survivor_the_gate_requeues_stays_off_the_card`): it is a
  run that had started before its owner was lost (a gateway restart) and is
  being rebuilt, which the queued
  listing names "waiting to resume", and counting it would put "N waiting to
  start" on the card after every restart. The pending-work guards keep counting it:
  it is still work the parent is owed. The count answers how
  many spawns wait to START; the lanes API's census of what each lane holds
  counts a resident run's resume entry as that lane's waiting work, a
  different question. **A store that cannot be read publishes nothing** and
  keeps the label (a false 0 would clear a card whose rows still wait), and
  arms the parent's one delayed re-read, `_QUEUE_DEPTH_RETRY_SECS` later, up
  to `_QUEUE_DEPTH_RETRIES` in a row; a frame published first disarms it, and
  a fresh request restores the budget.
  One label per parent, last writer wins: it is the verdict on the most recent
  row the gate judged for that parent, not a per-row ledger. A parent holding a
  memory-deferred row and then a capacity-queued one shows `concurrency_limit`
  until the deferred row is re-checked — which the pump does on the next
  eligible pump pass (after the admit wait, `admit_wait_secs`, default 30 s, or
  sooner on a memory wake — but only once the pass can reach the pick:
  `_drain_queue_sync_impl` returns before it while the cap has no free slot,
  and while the in-startup bound `_startup_cap` is full, and the row is not
  revisited until a slot opens or a starting child leaves startup),
  re-labelling it or starting it. So the label has no fixed staleness bound:
  it stays as it was until the row is picked on an eligible pass. This is accepted: the
  alternative is a per-row label reconciled on every emit, for a chip that
  states a count, and a stale label always reads as a wait that
  does exist for that parent.
  An event without `reason` (nothing labelled, or an older gateway) leaves the
  dashboard on its default "queued behind the concurrency limit" text; the
  memory and memory-pressure kinds render their own sentence
  (`website/src/pages/chat/subagentQueuedReason.ts`), visibly on the run card
  and the composer chip as well as in their tooltips, and with a figure-less
  sentence when the event names the kind but not the numbers. The dashboard
  keeps the count and its parsed reason per parent slot
  (`chat.subagentQueued` / `chat.subagentQueuedReason`) in the
  `sseSubagentQueued` reducer (`website/src/store/chat/subagents.ts`), which
  rewrites or clears both on every frame, so a count never sits under a stale
  reason.
  **The slot list carries the published depth, so a missed frame heals.** Every
  frame goes out through `_fire_event`, which first records its `queued` in the
  manager's `PublishedQueueDepths` (`subagent_manager/published_depth.py`): the
  last published depth per parent, never a fresh read, so the slot list needs no
  store read on the loop and cannot disagree with the frame stream. 0 is not
  stored, a parent end forgets its entry (`cancel_for_teardown`), and the table
  is capped at `MAX_PUBLISHED_PARENTS` (oldest publisher dropped; it reads 0 until
  its next frame). A held entry is re-derived from state: when a child of a
  parent with a non-zero entry starts or ends (`subagent_spawn`,
  `subagent_done`), `_fire_event` asks the parent's burst for a heal read, which
  publishes only a depth that differs from the held entry, unless it answers the
  parent's armed re-read after an unreadable store: that re-read is disarmed by
  the heal's read, so the heal publishes the frame it owed, including a new wait
  label at an unchanged count. A path that pops or
  ends a row without its own emit therefore publishes the real count at the next
  lifecycle edge instead of leaving a count the slot list (and a reload's first
  `slots` frame) would keep re-sending, and a path that did emit is not
  answered with the same frame twice. `serialize_slots` puts it on each row as
  `subagents_queued` (an int, 0 when none) beside `subagents_running`, routed the
  way the frames are: each entry lands on `subagent_event_slot(parent)`, and
  entries sharing a tab sum, so a cron tab (`cron-<job>`) reports the runs that
  publish under `cron:<job>:<run>` or `cron:<job>:<agent>`, not its linked
  `cron:<job>` key alone. Running children give the row two fields.
  `subagents_running` is `running_agents_for` the tab's own session key, the
  exact-key probe the server's gates ask (Resume all's
  `collect_interrupted_idle`, Continue's attached-sub-agents refusal), so the
  Resume all button's count stays the press's `total`.
  `subagents_running_routed` is that OR any running child whose
  `subagent_event_slot(root_session_key or parent)` is the tab
  (`slots_frame._running_by_slot`, one pass over `SubagentManager.running`), as
  the Subagents panel draws them: a cron tab whose runs' children run, and a chat
  whose nested child (parent `subagent:<id>`) still runs. Only what the row shows
  reads it (`showsSubagentWork` in `website/src/pages/chat/sessionLane.ts`: the
  session lane and the delegated pill); a prediction of what the server does
  (the close prompt, broadcast delivery, Resume all) keeps the exact-key field,
  and an interrupted row stays in Waiting, since Resume all still offers it.
  `_subagent_row_fields` builds the three fields for both frames. Known limit:
  Resume all still counts and resumes an interrupted cron tab whose runs'
  children run, as before. On `subagent_queued` as on spawn/done, the gateway
  schedules its debounced sub-agent push, `DashboardState.push_subagent_patch`:
  each lifecycle flush re-states `subagents_running`/`subagents_running_routed`/`subagents_queued` for every
  live slot not under construction in ONE `slot_patch` frame to patch-capable
  tabs. It recomputes the counts the SAME way `serialize_slots` does, without a
  diff cache. The flush runs only on lifecycle events, not idle ticks, so an idle
  fleet costs no frame. Repeated counts are idempotent and self-healing: completion
  corrects a tab whose connect snapshot caught an intermediate running state,
  even when the counts match those sent before that tab connected. Legacy/SSE
  consumers get the full list through `push_slots_update(legacy_only=True)` on
  every lifecycle flush; if a full SSE queue dropped a list, the next flush
  requests it again rather than treating the attempted broadcast as delivery.
  No full list is serialized when there is no legacy audience. The dashboard
  applies the field on every
  `slots` push AND on a `slot_patch` row that carries it
  (`reconcileSubagentQueuedFromSlots`, from `hooks/websocket/slotList.ts`) to every
  row, ahead of the identical-frame skip (a push equal to the previous one still
  corrects a count a frame moved in between), so a client holding a stale count —
  on screen or a background session — is corrected by the next push or patch. A row
  without the field (a metadata `slot_patch` for a pin/rename/folder/lineage, an
  older gateway) leaves its count alone, and the wait label is kept while the count
  is non-zero. A full-list row with a non-zero count also carries
  `subagents_queued_reason`, the wait label (`reason` and its figures) of the
  newest labelled frame routed to that tab, recorded beside the depth and
  forgotten with it or by an unlabelled frame; the client restores the label
  from it, so a reload, which saw no frame, still says why the rows wait.
  Only the pushed frame or patch reconciles, never the
  `fetchSlots` GET: the push is ordered with the `subagent_queued` frames on the
  same socket, and a GET answer can land after a newer frame.
  **A queued child is never Working.** The board's Working lane and the row's
  live-work checks read `selectSidebarStartedSubagentCounts` (running, tool and
  pending cards), never the queued count, so a parent is Working only through its
  own turn (`running`, which stays true while it blocks in `spawn_sub_agents`) or a
  started child. A row whose children are all queued shows a static
  "Waiting for free RAM" badge for a memory wait (`isMemoryWait`: `low_memory`,
  `memory_pressure`) and the queued count otherwise, with the wait's sentence as
  its tooltip. `selectSidebarSubagentCounts` (started plus queued) stays the
  reading for "this session still owns sub-agent work": the row's count label, the
  turn-done chime, stale collapse; the ⌘W close gate confirms on queued children on
  their own term.
- `POST /api/spawn` answers the DEFERRED kinds (`DEFERRED_QUEUED_REASONS`)
  with `status: "queued"`, `reason` and `reason_detail` under the same `id`;
  every reader of that answer relays it: `spawn_run` prints a
  `Queued N subagent(s). Not started yet: <detail> …` group apart from the
  `Spawned` group (same `N subagent(s).` marker and `  <id> (<agent>): <task>`
  lines, which is what the dashboard's inline run card parses — a queued-only
  wave still gets its card), `spawn_sub_agents` appends a
  `{"status": "queued", ...}` record for a member that had not started when its
  wait ended (and reports it only there, never also as an error), `kirocrew spawn run` prints `Queued subagent <id> …`, and the
  channel `spawn <task>` keyword (`messaging/commands.py`) replies
  `⏳ Queued subagent …` with the reason instead of `🚀 Spawned subagent …`, and
  `⚠️ Subagent … was not started: <error>` for a refusal (a terminal record, not
  None). A
  `concurrency_limit` wait keeps `status: "spawned"`: it is the ordinary wave
  shape and clears within seconds. Neither the admission verdicts nor the memory
  pricing (`_startup_memory_reserve_gb`) are touched by the label.

### A run's MCP servers (`mcp_servers`)

`spawn_run` and `spawn_sub_agents` take a call-wide `mcp_servers` list (both MCP
schemas, `SPAWN_RUN_SCHEMA` and `SPAWN_SUB_AGENTS_SCHEMA`). `POST /api/spawn` reads
it in `dashboard/spawn_mcp_scope.spawn_mcp_scope`, after the run's
execution record is derived and before the manager counts the submission:

- A run on the default agent or the worker mirror
  (`automated_mcp_scope.narrowed_templates`) with nothing named keeps
  `kirocrew-core` only (`worker_mcp_selection.CONDUCTOR_CHANNEL_SERVERS`; the
  default agent carries no `kirocrew-work`) when the run starts on KAS. On claude,
  codex and pi, whose harness mounts servers from its own config that the gate cannot
  tell from Kiro Crew's, it keeps every server, as with the preview off, and the
  receipt's note says so (`automated_mcp_scope.child_selection`, on the run's own
  backend, `mate_worker.subagent_start_backend`). A named server is kept beside it.
- A run on any other agent, and a Bot's run (its record names the Bot: its
  `member_id`, or for an older Bot with no persisted id its member selection,
  `automated_mcp_scope.run_member`), keep that agent's own servers when nothing is
  named; a list narrows them.
- A person's own typed turn in their own dashboard chat on the default agent, not
  narrowed, keeps every server for a run that names nothing, as with the preview off
  (`dashboard/messaging_api/spawn.py`: the call's session is the chat's, under the
  chat's live turn token, a person typed the turn from the dashboard with no channel
  text in it, `spawn_mcp_scope.turn_is_a_persons_own`, and
  `kas_engine_subagents.own_agents_keep_their_servers` holds). The owner's turn and a
  Shared Crew teammate's are alike: while roles are off every admitted person holds
  the owner's rights. A run started from any other turn of that chat (a sub-agent
  completion, an auto-nudge, a cron or loop wake) takes the default above.
- The `mcp_servers` text both tools list says the same: on kas a default-agent child
  gets only `kirocrew-core` (a worker's also `kirocrew-work`) unless a person typed
  the turn or it is a Bot's run, and any other child keeps its agent's servers
  (`fabric_fields_on._CHILD_MCP_SERVERS_PROPERTY`).
- The names are checked against the run's spec narrowed by the parent's own
  selection, so a run never has more than its parent (`unknown_mcp_server`).
- Off `worker_mcp_selection.SELECTION_BACKENDS` (kas, claude, codex, pi) a list is
  refused `mcp_selection_unsupported`; with none, every server is kept and the
  receipt's `mcp_note` says so.
- A refusal is a 400 before the submission is counted, so it carries no `counted`.
- The receipt carries `mcp_servers_left_out` (the left-out names that may be shown,
  `worker_mcp_selection.shown_names`), `mcp_servers_left_out_more` (the rest,
  counted) and an `mcp_note` line, which both tools print once. The run's first prompt carries the `[WORKER MCP]` "not given"
  block (`context_assembly/worker_mcp.turn_block`, which for a `subagent:` key
  renders only that block), and Crew's gate refuses a withheld server's call with
  `mcp_server_not_given`, telling the run to say so in its reply. The servers a run in a
  remote workspace reaches it by are never withheld
  (`worker_mcp_selection._serves_remote_workspace`).
- The selection is on the run's own record (`subagent:<id>`), so every projection
  of that session reads it, and a continuation re-binds the same record.
- **Adding one later.** `spawn_continue(mcp_servers=...)` is the way to add a server
  a run reported missing (`dashboard/continue_mcp_grant`). The fence
  and the write are `mcp_grant_record.grant`, the one `work_grant_mcp` uses, with the
  continuing parent as the granter: only the run's recorded parent (`parent_session`
  in its `state.json`) may name servers, any other caller is refused
  `not_the_runs_parent` (403); a name must be one the run's own spec gives, narrowed
  by the parent's own selection without its grants (`starter_scope`), on a backend
  that narrows a session. A continue that names no servers is unchanged. The grant
  is written inside the continuation's own claim (`continue_conversation_async`'s
  `_grant`, `ContinueGrant.around`), after the wait for the run's close and the busy
  checks, and is taken back before the claim ends, so any other continuation of the
  run meanwhile is `conversation_busy`. Every refusal writes nothing; what a run
  gained, a refusal and a take-back are each audited (`spawn.continue.grant_mcp`). A
  dispatch that fails, raises or is stopped before its claim after the write puts
  the record back. A stale mirror with a named list is a 400 `worker_spec_stale`
  (on `spawn_run` too); a compare-and-set miss inside the grant, or a record that
  cannot be put back because another write landed first, is a 503
  `outcome_unknown`; the admitted child is abandoned
  on every refusal of a run known not to have started, after the undo
  (`continue_mcp_grant.abandon`). A dispatch that raises
  is different: its run may have started, so the grant is put back, the admitted
  child is left as the new-run route leaves it on a raise (not abandoned), and the
  answer is 503 `outcome_unknown` (`continue_mcp_grant.dispatch_raised`). A
  cancel there (gateway stop) puts the grant back the same way, under main's
  `_drain_before_cancelling` so a second cancel cannot cut it, and re-raises; the
  dispatch itself is not shielded. Known
  limit: a raise after the run started (`spawn_async`'s awaits after
  `claim_and_start`: `taskq_child_registered_async`, `await_pending_defer`,
  `_drain_queue`) takes the servers this call added off a live run's record. A run
  that loaded after the grant keeps them until it next loads; a kept KAS session
  marked by the grant re-projects at its next turn from the record without them; a
  later load reads the record without them. Its "not given" block lists them again,
  and its parent names them again on its next `spawn_continue`. A run with no selection
  (a named agent's) is left as it is and the reply says the list was not applied.
  The names go to `mcp_granted` and last for the conversation; a run reloaded from
  disk reads them at `session/load`, a kept KAS session still loaded is marked for
  wire re-injection, and the run's "not given" block reads the new set. A kept KAS
  session whose background command still runs takes them at its first turn after that
  command (`agent_sdk/grant_reinject_fabric.py`), since the re-injection would end it. A kept
  session still loaded on any other backend keeps the servers it loaded with until it
  next loads: no reload is built for it. In both cases the reply's `mcp_note`
  (`continue_mcp_grant.NEXT_LOAD`) says this run continues without them. A child the
  run opens takes its `mcp_selection` without them (`automated_mcp_scope.child_selection`).
  A continue with no list is unchanged, and `spawn_steer` takes none.

### Parent agent spec allowlist (`toolsSettings.subagent.availableAgents`)

kiro-cli defines `toolsSettings.subagent.availableAgents` for its own built-in
`subagent` tool: a glob list of the agents an agent may spawn, and **omitting it
allows all**. It is read under every sub-agent spelling kiro-cli accepts
(`crew`, `agent_crew`, `agentCrew`, `subagent`, `use_subagent`); as in
kiro-cli, the first one the spec sets wins whole and the rest are ignored
(`spawn_allowlist`, through `canonical_tools_settings`). Kiro Crew's sub-agents come through `spawn_run` /
`spawn_sub_agents` rather than that tool, so the gate honours the same
declaration itself (`subagent._vet_parent_available_agents`, called from
`spawn_impl` right after `_vet_spawn_governance`):

- **Parent** = the kiro agent template the CALLING session runs as, read from
  its execution record (`read_session_execution(parent_session_key).template_id`)
  and resolved in the user-level agents directory the way `agent_spec_path`
  resolves a name (declared `name` wins, filename stem is the fallback; two
  specs declaring the name are both applied, tightest-wins).
- **Project scope.** For each project directory the parent session may run in
  (`subagent.parent_project_dirs`, answered by the resolver the gateway installs
  with `set_parent_project_resolver`:
  `_shared.session_project_for_spawn_gate` returns a sub-agent parent's run
  cwd, or for a chat parent BOTH its live session's bound cwd
  (`provider.cwd`) and the project of the slot whose effective session key IS
  the parent's — a `set_project` change only stages the slot's project until
  the next cold start, so the running agent's directory is still applied —
  never `active_project_dir`'s "the one project every slot shares" guess),
  `<project>/.kiro/agents` is resolved by the same rules, through the
  same hardened reader under its own SEL label (`spawn_available_agents_project`)
  and its own `_PARENT_PROJECT_ALLOWLIST_MEMO`. Its lists are ADDED to the
  user-level ones and the target must satisfy all of them. kiro-cli lets a
  project spec shadow a user-level one; the gate does not pick a winner, so
  honouring the project scope only ever narrows. Every unreadable or
  unscannable rule below applies to the project directory too, and either
  scope answering UNKNOWN refuses. Every entry point resolves it the same way
  (`subagent.parent_template_spawn_policy(parent_session_key, template)`).
- **Unresolved parent = surfaced.** When the project directory is unknown (no
  resolver in this process, a session with no slot project, a sub-agent run
  with no cwd) and no user-level spec names the parent, a project-scope
  declaration may exist that the gate cannot see. The spawn keeps the
  admission it had, and the gap is logged at WARNING once per name and written
  to the SEL as a `spawn_run` tool invocation with outcome
  `parent_spec_unresolved` on every occurrence. Read with one
  fresh walk through the hardened reader (`_scan_parent_spawn_allowlists`),
  memoized per directory in an `AgentsDirMemo` pinned to
  `agents_dir_revision` (names, mtime AND ctime, size, inode, mode, link
  count, the in-process spec generation, and a SHA-256 of the bytes of any
  entry younger than the racy window, or of every entry on Windows, where
  `st_ctime_ns` is creation time) — a
  blocking read, so it never runs on the gateway loop: the
  event-loop entry points resolve `subagent.parent_spawn_policy` (parent
  template + declaration) through `asyncio.to_thread` and hand it to
  `spawn_impl` as `_parent_spawn_policy` — `spawn_async` derives the template
  from the parent record it already read off-loop, `/api/spawn` from the
  `parent_execution` it admitted (a parentless request passes `("", ())`, and
  so does a parent with no record, whose child the route admits from the
  parent's live selection as `resolve_spawn_execution` does),
  and the durable pump re-resolves it off-loop before each drained row's
  re-check — while the synchronous `spawn()` computes it inline for callers
  that are not on the loop. The policy a row was admitted under is NOT stored
  with it: a queued row waits on capacity, so the wait is unbounded in time
  and the declaration may be tightened while it waits. Every drain reads it
  fresh -- the durable pump off-loop before its re-check, the in-memory
  queue's synchronous drain through the gate's inline fallback, a memo-pinned
  read (`_PARENT_ALLOWLIST_MEMO`) that is a `scandir` in the ordinary case and
  a full parse only when the memo declines to pin. Neither catalog snapshot is
  used: `parsed_agent_specs` revalidates on
  entry names and mtime alone, so an mtime-preserving rewrite of the parent's
  spec (`cp -p`, `rsync -t`, a restore) would serve its previous, permissive
  allowlist for ever; the non-blocking `cached_agent_specs` serves empty rows
  on a cold cache, and an empty read would admit a spawn the declaration
  forbids. When the revision cannot prove freshness (a symlinked spec, a
  young entry it cannot hash, more bytes than its digest budget) the walk
  simply runs uncached.
- **Target** = the EFFECTIVE child template (`execution.template_id`: explicit
  `agent`, the inherited parent template, or a `crew=`/`target_member` member's
  `kiro_agent`), matched with `fnmatch.fnmatchcase` against each glob. Only
  when the VERIFIED calling app (`execution.app`, bound by the SpawnSDK and
  re-proved by `_validate_app_agent_ownership`) is spawning its own
  `<app>--<name>` is the bare `<name>` tried too — the name the app's own spec
  lists. A `--` inside any other installed name is just a name: an installed
  `rogue--reviewer` does not satisfy a `reviewer`-only list.
- **Unreadable parent spec = refuse.** The hardened reader folds an
  unparseable, oversized, broken-link or sensitive-symlink spec into "no
  spec". kiro-cli resolves a name by its DECLARED `name` first, under any
  filename, so when no readable spec declares the parent's name and any spec
  file in the directory (`iter_agent_spec_files`, minus the `._` AppleDouble
  sidecars the reader rejects by design) did not parse, that answer is UNKNOWN
  — the declaration may be inside the very file that did not parse — and the
  gate refuses with the same `agent_not_available` code rather than failing
  open. The refusal names each unreadable file as
  `'<file name>' (<user|project> scope): <parse error>`, up to five and then
  `(+N more)`, so a broken file shows up in the refusal as well as in the
  WARNING log line. The bound is applied before the scan memo keeps the answer
  (`_describe_unreadable_specs`): the memo holds at most five descriptions,
  and only those five files are read a second time to recover their errors.
  The descriptions travel with the answer, as the
  third item of the `ParentSpawnPolicy` the gate receives
  (`parent_template_spawn_policy`), so a refusal names only the files of its
  own resolution, never those of another session that resolved the same
  template in a different project. A parent whose declaration is
  readable is never refused by an unrelated broken file. The accepted cost: a
  parent with no user-level spec at all (a project-scope or edition agent)
  cannot be told apart from one whose declaring spec broke, so it is refused
  too while any spec file is unreadable, and admitted again once the file is
  repaired or removed. An agents directory that exists but cannot be scanned
  (probed with `os.scandir` before the snapshot read, which folds a walk
  failure into "no specs") refuses too, while an absent directory declares
  nothing; and so does a parent session whose execution record exists but
  cannot be read (`ParentRecordUnreadable` → policy `("", None, ())`): an
  unreadable parent is not a parent without a spec. A caller with no session,
  or a session with no record, is parentless and unrestricted.
- **When it bites**: ONLY when the parent's spec declares the key. No parent
  (a direct `POST /api/spawn` with no session, a test), no spec for the
  parent, or a spec without the key is "allow all" — every session whose agent
  never wrote the key keeps exactly the admission it had. A declared value that
  is not a list is an EMPTY allowlist (declared, nothing allowed).
- **`trustedAgents` is not read.** Upstream it means "run these sub-agents
  without permission prompts"; treating it as an allowlist would refuse spawns
  the operator never meant to forbid.
- **Intersection, not replacement**: the governance gate
  (`capabilities.spawn.scopes.agents`) runs first and both must admit. This
  check only narrows what the spec grants; it never widens a governance denial.
- **Refusal**: a policy refusal before the row is persisted, audited as
  `outcome="denied"`, with `error_code=agent_not_available`
  (`subagent.AGENT_NOT_AVAILABLE_CODE`) and prose naming the parent,
  `availableAgents` (the setting's own name, which every sub-agent spelling
  shares) and the allowed globs (grammar-checked, redacted, bounded like every
  rendered roster). `spawn_run` short-circuits the rest of a wave on this code
  exactly as it does on `agent_not_found`.
- **Not covered yet**: a project-scope parent whose project directory the
  gate cannot resolve (see "Unresolved parent = surfaced" above) is audited,
  not refused. The advisory spawn-tool roster and the Slack cron default
  substitution read the user-level scope only. There is no warning when a spec
  declares the key but the session's `tools` lack the kiro-cli `subagent` tool.

The spawn tools advertise the same view: `spawn_run`'s "Valid names right now"
roster and `spawn_list`'s "Available agents" line drop the names the parent's
declaration forbids and say so
(`mcp_tools.spawn._parent_allowlist_filter`). That is advisory — the tool
server resolves its own session's template best-effort and filters nothing
when it cannot — and the gate above is the decision. The roster rides once, at the
end of `spawn_run`'s description: its `agent` and `agents` fields and
`spawn_sub_agents`' `agent_or_mode` point there or at `spawn_list` instead of
carrying a second copy in every request.

The contract's `spawn_run` bullet sends an agent the person names to `spawn_run`
(`kas_engine_subagents.NAMED_AGENT_SENTENCE`). Claude Code's own agent tool lists only its
own types, so without that sentence a session there answered that a named Kiro Crew agent
does not exist.

Both rosters also list an agent whose spec mounts nothing
(`client_mcp_array.spec_is_toolless`, judged on the spec a spawn of that name
runs: `declared_spec_claim` with `agent.spec_pins`, unmarked when that answer is
ambiguous or refused) after the agents that have tools, marked
`(no tools)` (`mcp_tools.spawn._roster_with_tools_first`), so the cap on
`spawn_run`'s roster cuts such names first. Such an agent, `kirocrew-lite` among them,
can only answer in text; a bare name in front of a model read like any other
child, and a file job sent to one was lost. The mark is advisory: the agent stays
spawnable by name, and the gate is unchanged. Both rosters list the user-level folder only (`list_agents()` with no project dir); a
row of another scope (an edition's catalog row) is left unmarked, because the
resolver judges only specs in that folder. The judgement reads those specs from
the `agent_discovery.parsed_agent_specs` snapshot, revalidated by the folder
signature `list_agents` uses, so a `tools/list` built again while no spec changed
opens no spec file.

### Parent agent spec denies (KAS runs)

A run that names another agent than its parent's is held, on KAS, to what its
parents' specs deny as well as to its own agent's: the command the parent's
`denyByDefault` allowlist, `deniedCommands`, write allowlist or `deniedPaths`
refuses, the URL its `web_fetch.blocked` names and every `permissions` deny are
refused in the run too, whatever the run's own agent grants. Nothing a parent
ALLOWS reaches the run (the next section is the one exception). This manager's
part is one call: `_run_inner` notes the
run's parent session as execution starts
(`acp.kas_parent_limits.note_parent(session_key, info.parent_session_key, <dir>)`), the
point every start passes (a first start, a queue drain, a retry, a continuation on
an older run's key, a recovery). `<dir>` is the directory the parent's session is
bound to when the parent is itself a run this manager holds (`_run_on`, its
`_session_cwd`), else empty: a run started with no `cwd` has no other directory
the walk could anchor its path limits at. The KAS harness reads that note and the run
record's `parent_session` when it builds the run's session; the rules, the
fail-closed cases and what is not covered are in
[security](security.md) (*A `spawn_run` child on another agent*). A run whose
parents deny nothing and every run on another harness are unchanged. So is a run
on its parent's own agent in its parent's directory; in another directory that
parent's limits hold it too, anchored where the parent runs.

A continuation never runs on the session an earlier run of its conversation is
ending, so it is held to the session that continues it. A run ends its session by
releasing the lease and resetting it with no await between the two
(`_teardown_run_session_impl`); the reset pops the session in its first hold of
the registry lock, and a `get_or_create` that waited on the lease validates under
that lock after the pop, finds the key unregistered and starts a session of its
own. `test_subagent_continuation_teardown_window.py` drives that order on the
real session manager, with the registry lock free and held, and pins that the
teardown keeps the two steps adjacent. The one case outside it: a reset that never
reaches its pop (it waits out its timeout on the registry lock, or raises first)
leaves the session registered while the teardown's fallback kill runs, and a
waiting claim can hold it until that kill lands.

### Founding agent grants (KAS runs, KAS sub-agents preview on)

With the "KAS sub-agents" Feature Preview on, the one exception to "nothing a
parent allows reaches the run": a KAS run that names another agent than the chat
that founded its chain runs without a permission request only what that chat's
agent runs without one. The grants in the run's own agent file do nothing, and
every `ask` and `deny` of every agent above the run and of its own file still
holds. The founder is the chat at the top of the chain, so a grandchild runs on
the root chat's grants whatever the run between them grants. The KAS harness
does it in the same session build that holds the run to its parents' denies
(`acp.kas_parent_grants`, reading the same parent note); this manager adds
nothing. A grant that names an MCP server reaches the run by name, as on
kiro-cli: the run's own server of that name answers without a permission
request, set up the same way or not, and whether or not the founding agent
holds a server of that name. A `*` in the founder's `allowedTools` and an
`mcp` allow rule with no `match` name no server and hand the run no MCP grant,
alike or not (`test_kas_parent_grants_server_name.py`). Three holds keep a run
from running unasked what
its founding chat is asked for: a server's `autoApprove` verbs, which name no
server, need the same server on both sides, a
grant of commands or paths needs the founding chat's own directory, and a
founding agent with its own PreToolUse hook hands down grants only to a run
whose own spec carries the same hook. A Bot's worker
started as a run keeps only the grants both its own file and the founder hold.
A run on the founding chat's own agent keeps its own grants and gains the `ask`
rules of the agents between the two.
A running session keeps what it registered; the run's next session reads the
preview again. Preview off or never set, a run with no parent session and every
other harness: unchanged. Rules and fail-closed cases:
[security](security.md) (*KAS sub-agents preview on: the founding chat's grants*).

### KAS engine sub-agents beside this manager (the `kas_subagents` feature preview)

On KAS with the `kas_subagents` feature preview on (default off), every chat on an agent
Kiro Crew ships or builds (a dashboard chat, a crew member's, a cron run, a messaging
channel's; never a conductor's) can hand in-turn fan-out to the engine's own sub-agent
tool and the in-memory `kirocrew-helper` agent, a copy of the chat's own agent
(`acp/kas_engine_subagents.py`, [acp-client](acp-client.md)). A conductor's own chat
and a Bot's own thread never mount it; the sessions they create (a dispatched
worker, a Bot worker chat) do. In every mounted chat the agent entry excludes
`spawn_run` and `spawn_sub_agents` and the contract names the engine's tool in their
place. The tool also reaches the person's own agents that pass the KAS target
projection, at most `MAX_SUBAGENT_TARGETS`; outside a person's own dashboard chat on
the default agent and member `default`'s chat on it, each holds only the MCP servers
it shares with the chat's agent ([acp-client](acp-client.md)). An engine sub-agent takes none of
`spawn_run`'s per-run options, so the built-in flows that pin a model, a backend or
a folder on a run (the local review lanes, llm-council) lose that pin in a mounted
chat. The engine's own tool text lists every agent it finds, the ones the
mount refuses included, and Kiro Crew cannot shorten that list, so the sentence
says it for the model (`ENGINE_ONLY_SUB_AGENT_SENTENCE`): the helper or one of the
user's own agents runs, the list names agents that will not, a refusal that reads
`deny subagent matching "*"` refuses that one agent (an own agent past the ones
tried; one left out after it was tried is denied by name), and no agent the tool
runs holds a Kiro Crew tool, starts a sub-agent or takes a model, folder or turn
limit. The helper's `description`, which the engine prints in that list, says what
the helper is, and its prompt (its parent's, then `CHILD_NOTE`) says what it lacks
and tells it to report a tool it lacks instead of working around it.
The person is not told which own agents were left out: that line is logged
(`kas_engine_subagents._held_children`). In the same chats on a person's own agent, an `excludedTools` list
run on kiro-cli is read as kiro-cli read it (`acp/kas_excluded_tool_cli.py`,
[acp-client](acp-client.md)). Nothing
in this module changes: `spawn_run`, `spawn_sub_agents` (still served to every session
and agent but the mounted chats above), the manager, admission, the memory gate and its
deferral queue, orphan recovery and every route stay, and serve every session kind
(`subagent:`, `cron:`, workflows, the task runner, Crew members, Bots, conductors
and their workers, channels). A KAS child never reaches this manager: it starts no
process, so the memory gate, `agent.max_subagents` and the per-child usage row do
not apply to it, nor do `agent.subagent_timeout_secs`,
`agent.subagent_max_credits` and a spawn's `max_turns` (the engine's own bounds hold it: 300 model calls, or an
hour with no progress, KAS engine 0.66.119), and it ends with its parent's turn. The KAS engine (0.66.117 and 0.66.127) has no
request that stops one of its sub-agents, or all of a turn's, while the turn goes on,
so a KAS child stops with the turn's Stop. Stop all (`POST /api/spawn/stop-all`)
stops this manager's runs as before and, only while the slot's running turn is on a
KAS client and holds an open, non-background `native:` card marked `engine`
(`run_control._open_engine_subagents`), also stops that turn (`stop_slot_turn`,
never escalating to a kill), which ends the parent's answer too; its reply then
carries `engine`, the number of such cards. The mark is the one the page's chip
counts for its "Stop all and the answer" label, so the press stops what its label
says: an unmarked native card on KAS (a custom agent's own engine sub-agents on
either value of the preview, a chat registered with the preview off) is not on the
chip and leaves the turn running. The cards are counted before the
manager's stop is awaited and the two stops run together: the manager's answers only
once the runs it stopped have reported to the parent, which a running turn holds
back, so in a turn with both kinds the turn's stop does not wait on it and the
request is answered. With none open the turn is left alone
(`test_stop_all_engine_children.py`). A chat whose only sub-agents are KAS children
shows no Stop-all control. The helper's prompt is its parent's, so it carries the same
Rules on what a shell or file tool must not do; they are guidance, and the helper is
bounded by the same gate and sandbox as its parent. The helper holds its parent's
built-in tools and MCP servers under its parent's rules, and none of Kiro Crew's own
servers (each is launched with the parent session's key, and an engine sub-agent has
no session of its own), so it has no memory, skill, artifact, spawn, cron or message
tool: a task that needs one stays with the parent ([security](security.md), KAS
native sub-agent ceiling). With the preview off or never set, those chats use this manager's path
from their next session, and every other agent is projected as before the preview
existed.

**What the dashboard shows for a KAS engine sub-agent.** Such a child is a native
card (below, *Native subagents*). In a turn whose session registered the engine's
tool with Kiro Crew's helper (`dashboard/engine_subagent_cards.turn_runs_engine_children`:
the session handle's own record, `kas_shipped_helper_parent` naming the agent the
session runs now, which is the record its permission stamps read; taken once per
turn off the slot's live client) the card also
carries what the engine reported and is marked `engine: true` on its
`subagent_spawn`, `subagent_done` and replayed frames; a native card of any other
turn (a custom or AIM agent's own KAS children, kiro-cli, Claude Code, codex) is
drawn exactly as before. The preview's live value is not read: a chat keeps the
sub-agent path it was opened with, so a chat that mounted the tool keeps its engine
cards after the preview is turned off, a chat registered with it off gains none when
it is turned on, and a session registered again (a resume after a gateway restart)
answers by that registration. Stop all's count and a Stop's retirement of waiting
approval cards (`dashboard/stop_retires_approval.py`) read the same record. The KAS
roster row keeps three more fields off the
dispatch frame, bounded for storage and read by nothing else: `target`
(`rawInput.name`), `prompt` (`rawInput.prompt`, `NATIVE_CHILD_TASK_CAP`) and
`failure` (`rawOutput` of a `failed` frame). Each is shown, and each is kept as the
engine sent it, to its display bound plus `NATIVE_CHILD_SHOWN_LOOKAHEAD` (4096
characters): the handle cuts none for display and scans nothing, so a session whose
cards never show them pays for no scan.

**One display cut.** Every model-written string an engine card, its approval card or
its record shows is cut to its display bound by `engine_subagent_cards.shown_cut`
(`cut_unsplit` for a text already shown), and nowhere else: the task
(`ENGINE_TASK_MAX`), the agent (`ENGINE_AGENT_MAX`), a failed child's reason
(`ENGINE_REASON_MAX`, no longer than the bound the card's sync clips an error to, so
that clip never cuts it again), the approval card's task (`APPROVAL_TASK_MAX`) and
asker (`ASKER_MAX`), the record's task (`RECORD_TASK_MAX`) and a child's tool title
(`ENGINE_TOOL_TITLE_MAX`). A cut made before a redaction pass can split a credential
(a connection URI whose password ends at the bound, its `@host` after it) so that the
pass no longer reads it as one. Two passes run after a cut: the card's own, and, with
the owner's redaction setting off, the pass every reader who is not the owner gets
(the setting covers the owner's own view only, `docs/decisions/` 2026-11-15). So with
redaction in force the helper redacts and then cuts; where the pass stands down (the
owner's own chat turn) it keeps the text as written unless a scan in full shows the
cut would split something, and stores the masked text only then
(`redaction_seams.ALWAYS_REDACTED_SITES` lists it). The helper reads at most the
bound plus `SHOWN_LOOKAHEAD` (4096, the stream redactor's longest hold-back) however
long the string is, so a credential that runs further than that past a bound is cut
like text. Each string is cut once: the agent and the task when the card is drawn, the
reason when it closes, so a dispatch frame the engine repeats costs no scan. Tests:
`test_engine_subagent_shown_cut.py`, `test_engine_subagent_redaction.py`.

For a marked card:

- the task is the engine's `prompt` and the agent its `target`, not the title
  (`Sub-agent: <agent>`, the same for every child);
- a dispatch the engine still reports `pending` draws no card and starts no clock:
  it may be waiting on its approval card, which is the surface then. The card
  appears at `in_progress`;
- each of the child's tool calls is one `subagent_tool` frame carrying
  `tool_call_id`, `tool_count` and, for a later frame of a listed call that renames
  it, `is_update` (`child_tool_frame`; a card remembers its last
  `ENGINE_TOOL_CALLS_KEPT` calls). The id is held, matched and sent as its
  `liveness_key`: as the engine sent it up to `TOOL_CALL_CACHE_MAX_KEY_CHARS`, its
  digest past that, so a long id is bounded and still matches its own later
  frames, and a non-string id lists nothing (`test_engine_subagent_call_ids.py`);
- a `failed` end is an error with the engine's own reason (`Sub-agent execution was
  cancelled` after the turn's Stop; `The user rejected this tool call.` for a
  refused dispatch, which the engine names by its call id and which is therefore
  one card of its own, opened and closed together), or `ENGINE_FAILED_NO_REASON`
  when the engine gave none, and the result is empty, never the `(output in chat)`
  marker;
- the composer's wave chip lists it (`isChipSubagent`): one row per child with its
  task, live tool, time and tool count, counted in the running, done and failed
  figures. It has no per-row Stop, no Retry failed, and the 30 s inventory sweep
  skips it (`GET /api/spawn` lists the manager's runs only). While one is open the
  chip says in words that sub-agents inside the chat stop when the answer is
  stopped; a turn with only such children offers no Stop control, and beside a
  managed run the one control reads "Stop all and the answer", because that press
  ends the turn;
- its Subagents card has no Cancel (`DELETE /api/spawn/native:<id>` closes a KAS
  card and leaves the child running) and says the same sentence in its place, and a
  finished one says in words that the engine reports no credits or model for one
  sub-agent and that its credits are part of the answer's total.

The engine reports no credits, tokens, context use or model per child, so no figure
for them is ever drawn. Tests: `test_engine_subagent_cards.py`,
`test_engine_subagent_session_mount.py`, `test_engine_subagent_redaction.py`,
`website/src/test/SubagentEngineChildren.test.tsx`.

**The lasting record of a turn's engine sub-agents.** A marked card lives only in the
slot's in-memory tracker (50 cards, an hour, gone at a gateway restart), and such a
child leaves no transcript row of its own. So when a turn's footer goes on its reply
row (`_attach_turn_stats`, or `_attach_abnormal_turn_stats` for a turn that ended
otherwise), the same row takes `meta.engine_subagents`
(`dashboard/engine_subagent_record.attach_engine_record`): `{children: [...], more?}`,
one entry per marked card with `agent`, `task` (cut to `RECORD_TASK_MAX`), `end`
(`completed` or `failed` as the engine's terminal status said, kept on the card as
`engine_end`; `not_reported` when the turn ended first and Kiro Crew closed the card),
`reason` (the engine's own failure text, on `failed` only), `tools` (the newest
`RECORD_TOOLS_MAX` tool titles), `tool_count`, and `started_at` / `ended_at` (epoch
seconds: when the card opened and closed on the gateway's clock, kept only when both
are known and in order); at most `RECORD_CHILDREN_MAX` entries, `more` counting the
rest. Beside the list it keeps the whole batch's figures, unlisted children
included: `ends` (how many completed, failed, or were not reported) and a
record-level `started_at` / `ended_at` (first start, last end; a card still open
when the record is made, as on a turn whose engine died, counts to that moment),
which the card's counts and duration read. The record also takes `turn_credits`, the footer's own `turn_stats.credits` when
positive: the whole turn's, sub-agents included. Every other value is one the card
already shows; the task is cut shorter by `cut_unsplit`.
The engine reports no credits, usage, model or time for one child (no field on any
child frame of `test/fixtures/kas_native_subagents/two-helpers-turn.jsonl`; its one
`promptTurnSummaries` entry lists the children's tool calls), so no entry carries a
credit, model or time figure of its own, and no output is kept. A turn with no marked card stores nothing,
so a chat with the switch off or on any other harness writes no new key; a turn with
no footer stores no record. Nothing but the transcript reads the key: the reply draws
it as the card a `spawn_run` wave's completion is drawn as
(`SubagentCompletionCard.CompletionCardFrame`, from `pages/chat/EngineSubagentRecord.tsx`,
on both transcript hosts): "N of N subagents finished" when the engine reported every
end, else how many it reported; success and failure counts; the batch's duration from
the first start to the last end; the turn's credits, labelled as the whole turn's;
Panel where the host has a side panel; and Show details over one row per child (its
end, agent, how long it ran, task as plain text, a failed child's reason in the shared
`ErrorNotice` with no hand-off, since the row sits under a reply in hosts whose
composer draft is unsaved, and its tool titles). It opens on a failure, as the
completion card does. While the turn runs, ChatPage draws the same card at the foot
of the transcript (`EngineSubagentLiveCard`) from the store's cards marked `engine`
that carry this turn's `engine_turn`, with a spinning glyph and a ticking duration
while any child runs; a turn with no marked card draws nothing there. `engine_turn`
is a random key made once per turn (`engine_subagent_cards.engine_turn_key`), on
every spawn, done and replayed frame of the turn's engine cards and on the record as
`turn`: the live card takes it from a card still open (a turn's end closes them all,
so an open card is this turn's), keeps it while the turn runs and the slot's `turn_gen:turn`
identity stays the same (a queued successor turn starts with no idle in between), a replayed done frame of an engine card also carries its gateway `started`
so the duration reads the same after a reload, and the live card and
the reply's card share it as their framer-motion `layoutId`, so the card moves under
the reply as one element. A page opened after every child of a running turn ended
sees no open card and draws the record only at the turn's end. The duration and
credit chips sit in a wrapping row under the card's header, which does not wrap. Tests:
`test_engine_subagent_record.py`, `test_engine_subagent_record_timing.py`,
`website/src/test/EngineSubagentRecord.test.tsx`,
`website/src/test/EngineSubagentBatchCard.test.tsx`.

**Approval cards of an engine turn, display only.** A dispatch's approval request
names the call (`toolCall.toolCallId`) and not the task, so the KAS roster row also
keeps `dispatch_call` (the dispatch frame's `toolCallId` as its `liveness_key`, which
the request's id is looked up by too, so two long ids neither merge nor miss) and the
turn remembers each dispatch's task by it
(`engine_subagent_cards.remember_dispatch_tasks`, at most `DISPATCH_TASKS_KEPT` per
turn, which is the roster's own `NATIVE_CHILD_ROSTER_CAP`, so every dispatch the
roster holds can show its task; each task is the row's own string, bounded where the
row is written). A child's call request names its asker in
`_meta.kiro.requester.subagent.agentName` when the engine reports it, read into
`AcpEvent.requesting_subagent` (`session_handle_native_children.kas_requesting_subagent`,
kept to `REQUESTER_NAME_CAP` plus the same lookahead; the card cuts it).
In every KAS turn, the `kas_subagents` preview on or off, the permission row's meta
takes two more keys
(`approval_card_fields`): `subagent_task` (the task, redacted, `APPROVAL_TASK_MAX`) and
`asked_by_subagent` (the asker). The composer's approval bar draws them as a plain
text "Task:" line and an "Asked by sub-agent" chip beside "Raised by"
(`components/chat-input/ApprovalSubagent.tsx`). The preview does not gate them: a
KAS dispatch's request carries only its `Sub-agent: <name>` title, and the dispatch
frame never reaches the tool-input cache (`_handle_kas_subagent` routes it to the
roster), so without the task the card had nothing under its title. No gate, grant,
trust key, Slack mirror or audit reads either key; an engine that does not name the
asker (0.66.117) leaves the card as it was, and only KAS writes either
input, so no other harness's card gains one. Tests: `test_engine_subagent_approval_card.py`,
`website/src/test/ChatInput.engineSubagentApproval.test.tsx`.

### Kiro Crew's own generated specs are not sub-agents

Two kinds of spec Kiro Crew writes into the user-level agents directory — the
only place kiro-cli loads a spec from — exist for its own machinery:
the side turn's derived read-only spec (`<agent>--readonly`, recognised by the
owner marker its `description` opens with; `side.md`) and a skill-view alias
(`kirocrew-skill-view-*`). `agent_discovery.is_internal_agent_spec` is the one
predicate for both. A roster that offered one sent the model into a spawn that
failed: the read-only spec is written per side turn, and a kiro-cli that listed
its agents before then refuses the mode. So:

- every spawn roster leaves them out — `spawn_run`'s parameter roster,
  `spawn_list` (whose listing is otherwise unfiltered) and the unknown-agent
  refusal's `available:` list;
- `_validate_agent` refuses a named one with `agent_internal`
  (`subagent.AGENT_INTERNAL_CODE`), naming the base agent a read-only spec was
  derived from when that base is on offer. It is refused, not mapped onto the
  base: the base carries the grants the read-only copy strips, so a silent
  substitution would run the caller under more than it named. A PROJECT agent
  declaring the same name is the user's own — kiro-cli resolves it first — and
  is accepted. `spawn_run` stops the rest of a wave on this code, as it does on
  `agent_not_found`;
- an app does not own a spec derived from one of its agents
  (`<app>--<agent>--readonly` shares the prefix): both the SpawnSDK's
  ownership set and `_validate_app_agent_ownership` leave it out.

The match is on the owner marker, never the name alone: a hand-authored agent
that merely ends in `--readonly` stays listed and spawnable.

Spawn flow (`subagent_manager/admission/gate.py`), first matching rung wins. Rungs
1-4 are `admission/start_rungs.admitting_rung`, which a workflow the model starts
under the `interactive` and `reads` approval modes climbs too
([workflows](workflows.md), HTTP surface):
1. **YOLO mode**: skips approval, runs immediately
2. **Per-spawn `approval_mode="auto"`**: skips approval, runs immediately
3. **Parent trusted**: parent session has `approval_policy="auto"` (set by
   dashboard trust toggle) → skips approval, runs immediately. For a sub-agent
   parent, see `turn_session.approval_policy_of` (step 1 of the `parent_policy`
   chain below). A scheduled job on Trust counts too, one its Bot lends it included,
   which no stored policy carries (`turn_session.job_mode_starts`; for a workflow
   start, its launch's `answering_mode.Answer.with_no_chat`). So does a run that follows
   its chat's approve-for-me, on every backend (audit reason `approve_for_me`); a
   workflow start never does
4. **`hooks.auto_approve_subagent_spawn`**: skips approval, runs immediately

A run a non-owner's channel turn started, continued or steered, or one under such
a run (`SubagentInfo._owner_grants_withheld`, `messaging/owner_grants.py`), skips
rungs 1, 3 and 4, and `resolve_parent_policy` gives it no `"auto"` from the
parent's or founder's stored policy or from YOLO; rung 2's `"auto"` is not granted
to it from the parent's Trust (`_granted_approval_mode`). A run such a turn steers
loses, from its next call, the `"auto"` its own spawn mode, its parent's Trust or
YOLO gave it. The `agent.approval_mode` fallback and
`hooks.auto_approve_subagent_tools` are unchanged.

5. **`on_spawn_approval` configured**: enters `_spawn_with_approval`, which
   requests interactive approval through that callback. The wait is the
   callback's own: the dashboard gate allows 2 hours for an attended prompt
   (`DashboardState._APPROVAL_TIMEOUT`) and 180 seconds for a background run
   (`_BACKGROUND_APPROVAL_TIMEOUT_SECS`). Timeout or rejection frees the
   concurrency slot. The callback returns a `HostSpawnDecision` when the
   gateway answered with nobody asked ([slack-gateway](slack-gateway.md),
   background approvals item 7), so the crew-log decision says `by: host`.
   That includes a prompt whose window closed unanswered, on the dashboard
   alone or on a chat channel (`cause: approval_timeout`). A Stop or reap while
   a dashboard-only prompt is open raises through the callback, so the gate's
   own host-attributed cancel records it. A bare `bool` is a person's answer.
   A person's `False` ends the run `stopped` with `start_rejected`, never `failed`:
   the completion event, `spawn_status`, `spawn_list` and `spawn_sub_agents` say
   that the person rejected the start (`START_REJECTED_NOTE`), and `/api/spawn`
   carries `start_rejected: true`. The dashboard's row reads "Rejected" with no
   error notice (`SubagentActivity.startRejected`), and so do the launch card, the
   progress bar's count and the completion card; "Stopped" is only a run cut off
   after it began. The completion card reads it
   from `startRejected` in its meta (true on a lone run, a count on a wave's final
   digest, where those runs stay in `stopped`). A host's `False`, an unreachable prompt and a
   callback that raised keep `error` (`spawn rejected...`) and stay `failed`.
   `HostSpawnDecision` is defined in the leaf module
   `kiro_crew.subagent_host_decision` (re-exported by `kiro_crew.subagent`), so
   the channel seam returns one without importing `kiro_crew.subagent`.
6. **Otherwise**: rejected with `spawn rejected: no approval mechanism configured`.

When the parent session's Bot holds a `subagent` limit its upgrade move could not
carry (`mate_held_rules.held_spawn_limits`, given the parent's recorded Bot and its
live agent, or for a queued spawn the agent it ran at accept time,
`_parent_live_agent`), rungs 1-4 do not apply: the spawn asks on rung 5, or is rejected on
rung 6. Rung 5's prompt alone runs inside `mate_held_rules.held_call`, so of the
callback's own auto-approve shortcuts only a live YOLO answers it, for the Bot's
limit and never for a backend guard hold (below), and under the chat's Trust a
person's yes covers that limit for the rest of the chat's session; the run it starts
is not marked. `spawn_async` and the queue pump read that answer off the loop and hand it
to the gate as `_parent_held_spawn`; a synchronous caller's gate reads it itself.

**A backend that runs without the agent's own guards.** The guards are the agent
file's enabled `preToolUse` hooks, read from the file's own declaration
(`kiro_hooks.declares_pre_tool_use_hook`) whatever Kiro Crew's conversion keeps, and its
`toolsSettings` limits; keys that only grant (`allowedCommands` without
`denyByDefault`, a boolean `autoAllowReadonly`, read, write, `grep` and `glob`
`allowedPaths`, a read tool's boolean `allowReadOnly`, `web_fetch.trusted`,
`subagent.trustedAgents`, and the AWS tool's `allowedServices` list and boolean
`autoAllowReadonly`) and keys set to `false`,
`[]` or `{}` are not limits, and on KAS a limit is lost only when neither KAS's
translation nor Kiro Crew's gate refuses what it covers. Every start is judged through
one function, `subagent_backend_guards.start_guards`. It names the agent the start
runs (KAS's projection, else the agent asked for, else the agent the process was
launched as, else the run's template, where a bot selection runs as its worker) and
takes that name from `requested_start_agent.requested_start_agent`, the function the
run's own start (`run_turn`) and a dashboard chat's turns (`eager_spawn`,
`turn_admission`) take theirs from, so a start that names or records an agent is judged
as the agent it asks for. Known limits, not handled: an agent file that gains a hook
in the middle of a turn; a person switching the agent of an existing chat (only its
creation is judged); a new chat whose inherited record names no template, which comes
only from a direct call, an old record or a copy of one, and is judged as the slot's
agent; the session allocation starting another agent than the one asked for (a member
enrolled in capabilities runs its bound template); hooks on events other than
`preToolUse`; and a narrowed `tools` or `mcpServers` list. A backend Kiro Crew falls
back to by itself counts as a configured one. It
reads that agent's file through the reader the session uses: the project scope under
its own trust decision, and a bot's own worker as its merged worker spec, by member id
before the session exists and by session key once it does. So a spawn to a bot's
worker is held at admission on the same spec its start runs. The off-loop reading uses
`validate_cwd` for an explicit folder, so equivalent path spellings share the reading
for the starting agent and backend. A run-time failover hop
still reads a bot's worker as its stock file. Kiro CLI reads its own file, so nothing
is lost there. An agent only a checkout's `.kiro/agents` declares reads as
no file there (an untrusted checkout's spec never answers that reader, and KAS reads
the user level alone), so it is never held, refused or narrowed for its limits. Its
session still runs without some: a mirrored host runs the checkout's `toolsSettings`
as it runs any spec's, even when a live Bot owns a crewmate file of that name, and KAS
is handed none of it (KAS takes that Bot's file instead, so there nothing is said). So
beside a start that loses
nothing, a task of its own (`_tell_checkout_loss`) reads the checkout's spec
(`agent_sdk/checkout_agent_limits.py`), names its lost limits
(`checkout_lost_limits`) and says them once through `say_once`, in the places the
line below goes, on every backend. The start neither waits for that task nor fails
with it, and a run that has already ended gets no line. The task reads the checkout
and probes the harness that runs the limits before `say_once`'s lock (handing the
answer in as `way`), so the lock covers only the said check and the write and no other
start's line waits on the probe. Every blocking read of that task runs on its own
daemon threads (`_line_read`, at most `LINE_THREADS_MAX`), never on the loop's default
executor, and is awaited for at most `LINE_READ_TIMEOUT_S`; a read that finds every
line thread busy is dropped, not queued, and so is its line. That holds with no probe
hung: the threads may be busy only with ordinary few-ms reads, so when several different
checkout agents are delegated at once only 2 lines are said then (measured: 3 at once, 2 said;
10 at once, 2 said; 200 at once, 2 said). A dropped (agent, backend) is tried again at
its next start, which can drop it the same way; one that never starts again is never
said. The drop is the delegated line's alone: the mirrored chat notice reads the
session's spec in memory and never drops. One
task per (agent, backend) is pending at a time, at most `LINE_TASKS_MAX` in all
(measured peak 10-15 with 200 agents in waves of 50), and a pair worked out to the end
is not worked out again for `LINE_REPEAT_S`. Configuration gives a chat a backend through the configured default,
the member route or a bot's own harness pin (`subagent_backend_guards._configured_for`);
a backend named when the chat was created (its pick, `members.session_backend_pick`)
is not one. A start that loses a guard on a backend configuration gives (what it gives
the origin chat, with a workflow step's key resolved to its run's origin, and
`subagent_start_backend` with no backend named) starts with no prompt; the first time for an (agent, backend, lost guards) set one line says so: a
notice row in the origin chat when an open tab shows it (`_displaying_slot`, so a Task
Runner result chat and a workflow result tab are found too), else the run's
`guard_note`, which
its completion event, fallback notification, `spawn_status`, `spawn_list`, blocking
`spawn_sub_agents` records, and CLI `spawn list` and `spawn run` (stderr) carry.
That line and the prompt's sentence below
open with what does not run, the agent's guards as the subject (`guard_sentence`: a
`preToolUse` hook is named as the agent's check before each tool call), then name one
installed harness that runs it, or for a lost hook say none does (`harness_that_runs`:
of the selectable harnesses that can start here, never the one that loses it, the
install's default first, then Kiro Agent, then the first by its picker label; for a
lost limit only Kiro CLI is checked, and without it no harness is named). The prompt
(`guard_prompt`) then says what approving does (`_approving`: `Approving lets only
this sub-agent run go ahead without the check; the next one asks again.`, or `without them`
when more than the hook is lost or the file is unreadable) and ends there. The line
(`guard_notice`)
also says where to switch when it names a harness: in a chat tab the row's `meta`
(`kind: backend_guards`, `place: agent_harness`, `copy`) draws the copy with a link
to Settings > Agent Harness, and every other place (the run's `guard_note`, a
workflow log, a new chat's first row, a host with no router, channel mirrors) reads
`Switch in Settings > Agent Harness.`, or the bot's own Profile > Agent harness when
the origin's harness is a bot's (no link: no route opens that control). The name is
read with the guard reading, off the loop (`spawn_holds`, `say_once`'s worker
thread), and rides the hold as `BackendGuardHold.other`; an admission that reads
inline does not probe, so its hold names no harness. The gateway records each set said, with
where it was said, in a `guard-lines.json` file of the data home's sub-agents folder
(bounded, marked only after the line was written, under one lock per event loop): a
row in a chat ends it, a note on a result ends only more notes. A note on a sub-agent
run's result is recorded only once the terminal report hands that run's outcome to
its parent directly (`note_reached`); until then the gateway keeps the set in memory,
so no other run of it gets one. A report that is queued, given up on or ends any
other way forgets it (`note_unreached`), and so does a restart, so the next run says
it again. A wave member held for its digest keeps it in memory and is not recorded. On
any other backend the planned placement (the parent's process on the shared arm,
else `subagent_start_backend`) adds a `BackendGuardHold` to the held reasons: its
sentence goes ahead of rung 5's `spawn_run(...)` prompt. The dashboard decides such a
prompt one at a time on the Subagents panel's row, the card above the chat input (its
one-line form or that prompt's own row), the tool approval bar, the command-center
card, and the notification detail panel and feed row; each draws the whole sentence as
plain wrapping text beside its Approve control
(`website/src/utils/spawnApprovalText.ts` `spawnHoldReason`). Each surface
says it once: its label, heading or title names the task only (`spawnPromptLabel`),
and while the tool approval bar is up the card above the chat input leaves the
sentence to the bar. No bulk
approve covers it (the chat-input card draws no "Approve all" while a pending prompt
holds one, and an app embed's batch approve is not offered over a group that holds
one). The dashboard
record is `person_only`. On Telegram and on the Slack owner card such a prompt offers
approve or reject only, and a Trust press on it approves that one start and makes no
standing grant; every other held prompt keeps its Trust control. A dashboard chat's trust
does not approve such a prompt either: the gateway's spawn approval
(`turn_approvals._interactive_approval`) logs `subagent.backend_guards_held` for a
trusted chat when only a guard hold holds the prompt, and `subagent.bot_limit_held`
when a Bot's limit does. With nobody to ask,
or a host decision made with nobody asked, the spawn is
refused with the security-log reason `backend_guards_unapplied` (a new chat opened by `session_create` or
`work_dispatch` is judged by the same reader and has no card: [session-control](session-control.md)).
A prompt shown to a person whose window closed (`cause: approval_timeout`) ends as
any timed-out spawn prompt does. An approval records `(agent, backend,
guards)` as the run's `guard_consent` in its `state.json`; a continuation and a retry
carry it (`_guard_consent`; a durable queue row does not), and it covers a start on the
same agent and backend that loses nothing else. `acquire_session` judges each arm's
planned backend before the session is asked for, and `run_turn` judges the backend
of the session that came back before the first prompt (`turn_session.session_started`,
after the session's cleanup identity is recorded; the planned one when the
session names none); a start that needs a person
and has no consent fails with the refusal and its session is closed by the run's
teardown. A workflow step has nobody to ask: it is judged on the session it obtained,
before its first prompt, and a refused step's session is closed
(`judge_step_session`; see `workflows.md`). A configuration, run registry or dashboard state that cannot be read never
holds, refuses or fails a start that loses nothing, and for one that loses a guard it
gives no configured backend.

**Channel-side approval delivery.** The single host-wide
`on_spawn_approval` callback (built in `slack/gateway_runtime/subagent_wiring.py`) consults a
channel-neutral delivery seam (`messaging/spawn_approval_delivery.py`) FIRST,
given the spawn's `parent_session_key`. A channel dispatcher registers a delivery
hook keyed by its channel namespace (`register_channel_delivery("telegram", …)`);
the seam resolves the hook whose channel owns the parent session
(`messaging.link.channel_namespace_of`). A hook that returns `True`/`False` is the
user's in-channel decision; a `HostSpawnDecision` (`cause: approval_timeout`) is
the host's decline of a wait that elapsed unpressed; `None` falls through to the pre-existing
Slack-DM/dashboard gate, which still raises `SpawnApprovalUnreachable` when no
surface is attached. A hook answers `None` when no hook is registered for that
channel, when it cannot address the parent key (a `unified` dm_scope key) or the
originating conversation is no longer an authorized destination, when it could not surface the prompt — a send that raised, or a refused send its client
reports by returning no message id — and when its deny-by-default wait elapsed
unpressed after the channel's governance ceiling began to deny it: the hook asks
`spawn_approval_delivery.unpressed_wait_answer`, which answers a host decline
(`HostSpawnDecision(False, "approval_timeout")`, a real deny-by-default) while the
channel is still permitted and `None` once it is not,
so an unanswerable prompt never becomes a refusal in the operator's name (see
[messaging](messaging.md)). Telegram implements the hook over its existing
Approve/Deny/Trust inline keyboard (`TelegramDispatcher.deliver_spawn_approval`):
the press resolves through the same `on_callback` `a:` path as a tool approval, so
**Trust** grants parent-session trust via `add_trusted_session` and a later spawn
from that session is auto-approved by the parent-trusted rung. Discord implements it
too (`DiscordDispatcher.deliver_spawn_approval`), over its existing Approve/Deny
buttons on the same `on_interaction` `a:` path, with one difference: no Trust rung
(standing spawn trust is granted from the dashboard). Consulting the channels
governance ceiling (`channel_inbound_permitted`) before anything is armed is not a
Discord peculiarity but a requirement of the seam: every channel's press path drops a
non-reject press under a governance deny, so a prompt posted into a denied channel
can never be answered and its wait hands the gate a deny-by-default nobody pressed.
The seam reads it once for every hook, before invoking one. Discord adds a single
re-read of its own on the direct route, after the peer's DM channel is opened: that
open is a full round trip inside the hook, so the seam's answer can go stale across a
gap the seam cannot see. The seam is in-memory
only (dies with the process); each hook is registered on its channel's startup and
unregistered on client shutdown. There is no per-agent `auto_approve_spawn` rung.

**Delivery order.** A spawn-approval prompt that reaches `_spawn_with_approval`
is offered to surfaces in this fixed order, and the search stops at the first one
that answers:

1. **Originating channel hook** — the channel-neutral seam above. A `True`/`False`
   return is the user's in-channel decision and a `HostSpawnDecision` the host's
   decline of an unpressed wait, each used verbatim; `None` (no hook
   for that channel, or it could not surface the prompt) falls through.
2. **Slack owner DM / dashboard fallback** — the pre-existing gate in
   `slack/gateway_runtime/turn_approvals.py` (`_interactive_approval`), which races a Slack owner DM
   against an attached dashboard client. A configured-but-unpostable Slack DM and
   an unattached dashboard both count as "no surface".
3. **Fast-fail backstop** — reached only when neither a channel hook nor a
   Slack/dashboard surface could show the prompt. Rather than park the run at
   turn 0 until the approval window closes, the gate (`raise_when_unreachable=True`)
   raises `SpawnApprovalUnreachable`, and `subagent_manager/admission/pump.py`
   turns it into an immediate refusal audited with `reason="no_approval_surface"`.

**The prompt's task text.** Every surface above, and the crew log's
`approval/requested` reason, gets one string built by
`subagent_manager/admission/spawn_preview.spawn_approval_reason`: the task is
redacted (exfiltration URLs, then credentials), screened, then clipped. A task
holding a control or format character anywhere (`_has_hidden_chars`, the same
screen tool approvals use) shows `spawn_run(task hidden: it holds characters that
change how it reads)` instead of its text. A task longer than 80 characters is cut
with `clip_preview` and names what is left out, inside the parentheses so the
dashboard's `spawnApprovalText.ts` parser still finds the task:
`spawn_run(<preview> … [+N characters not shown])`. The dashboard card of a cut task opens
the whole redacted text, up to `WHOLE_TEXT_CHARS`, as any card opens its input
(`spawn_preview.whole_text_of`, set around the ask and read by
`slack/gateway_runtime/turn_approvals.py`); a chat app's card keeps the one line. A task the
screen hid opens nothing.
The sub-agent itself always gets the whole `info.task`. Pinned by
`test_spawn_approval_preview.py`.

The backstop keeps two audiences apart on purpose.
The **operator** WARNING log names every auto-approve rung that would have let the
spawn through (`approval_mode="auto"`, parent-session **Trust**,
`hooks.auto_approve_subagent_spawn`, `hooks.auto_approve_sources`). The
**agent-facing** `info.error` names none of them: two of those rungs are
`config.json` edits — the sandbox seals that file read-only against an in-sandbox
agent shell, but a bypass recipe in the completion event would still hand an
unattended or prompt-injected agent the exact edit to ask the operator for, or to
make from an unsandboxed spawn, that removes its own gate. The agent error stays
terse ("ask the operator to open the dashboard and spawn again, or to enable spawn
auto-approval"). Because the channel hook and the Slack/dashboard gate own the
"which surface was missing" half while the backstop owns the rung list, the
refusal wording stays truthful as channels learn to deliver the prompt: the gate
never names a surface it does not know about, and the fast-fail sentence ("no
surface could show the approval prompt") is only ever emitted once every surface
above has genuinely declined to carry it.

### Tool Approval Cascade

When a subagent's tool call triggers `EVENT_PERMISSION_REQUEST`, the run hands
it to `tool_permission.settle` with the subagent's ladder
(`RunEventCoordinator._permission_policy` in `subagent_manager/run.py`). The
ladder decides it in strict priority order and answers it on the wire:

0. **Spec hooks** — the Hooks page's PreToolUse hooks, with the agent spec's own
   on a turn whose backend never runs them (`hooks.permission_pre_tool_block`): a
   delivered deny, a hook with no verdict, or hooks that cannot be read → reject
   with the gate's own reason
1. **Hook deny** — `hooks.on_tool_call()` returns `TOOL_DENY` → reject
2. **Hook auto-approve** — `hooks.on_tool_call()` returns `TOOL_AUTO_APPROVE`
   (the `auto_approve_tools` globs / read-only allowlist — a grant made by
   program NAME), honoured only after `name_grant.refusal_for_event(event)`
   confirms each program name in the shell command still resolves to the
   program it appears to name. A refusal DOWNGRADES to rungs 3–5 (never a hard
   block) and is audited as `outcome=auto_approve_declined` with
   `reason=name_grant`, the refusal code, and `tier=hook_auto_approve`. This
   matters most here: the subagent surface runs unattended, so an unverified
   shadowed name would be honoured with nobody watching. On Windows the check
   models the shell's lookup and returns per-command verdicts as it does on
   POSIX, except in two host states that still decline every name grant:
   `windows_lookup_not_modelled` when Windows cannot report where the user's
   Documents folder is, and `inherited_env_can_redefine_programs` (`AMBIGUOUS_ENV`) when a per-user PowerShell profile
   sits at one of the paths derived from it; neither applies to a session whose engine is one
   measured to start its shell without loading a profile. In those two states a headless
   subagent (no parent `auto` policy, no interactive approver) rejects shell
   tools its allowlist would otherwise grant.
3. **Parent policy** — `parent_policy == "auto"` → auto-approve. Resolved once
   at `_run_inner` start (see the chain below); an active global YOLO folds
   into this snapshot rather than being re-read per event. A revocation of the
   trust a stored `"auto"` was read from reaches a run already going: see
   *Revoked parent trust* below. With no `"auto"`, a run no chat is behind takes the
   live mode of the scheduled job it follows, the Trust its Bot lends it included, or
   the gateway's YOLO, read on each request (`turn_session.ParentMode`). A call that
   none of these approves runs on Kiro Agent's verdict while the chat's Approve for me
   reaches the run (`tool_permission.ApproveForMe`, [security](security.md), "KAS
   approve-for-me").
4. **Interactive callback** — the per-subagent `on_tool_approval_factory` when
   one is set, else `on_tool_approval` (races dashboard + Slack, 2h timeout).
   The gateway's `on_tool_approval` returns a `HostSpawnDecision` for an answer
   it gave with nobody asked ([slack-gateway](slack-gateway.md), background
   approvals item 7), and `CallbackResponder` records that prompt's crew-log
   decision as `by: host` with its `cause`. The run does not wait the prompt out:
   see *A card outlives its turn's wait* below
5. **Deny by default** — none of the above matched → reject

**A card outlives its turn's wait** (`late_approvals.LateApprovals`, one per execution of a
run, `SubagentInfo._late_approvals`, handed to the ladder as `Policy.late`). The run waits
`APPROVAL_FOREGROUND_SECS` (30 s) for a person, on rung 4 and on a deny rule's override card
alike, while `agent.tool_approval_timeout_secs` holds its default; when the owner chose
another value the run waits each card out. With no answer by then:

- The call is refused for now with cause `approval_deferred` (SEL reason `approval_deferred`),
  whose text says the card is open, nobody refused the call and its other steps can go on in
  calls of their own, and the run goes on. The
  approver keeps waiting in a task of its own, with its own window (2 h), so the card, its
  Slack post, its crew-log pair and every surface that answers it are unchanged. The same call
  made again meanwhile draws no second card.
- An answer is told to the agent in its running prompt where the harness takes a steer, and at
  the turn's end otherwise (`LateApprovals.prompt_runs`: one that comes after the prompt's
  completion is told at the end, and ends the wait for the run's background jobs, which is
  taken up again after that prompt: a job may wait for what the approved call does). A person's yes is kept for the call it is for
  (`deferred_approvals.agents_call_key`), the held limits or the rule its card named, and the
  run's authority then (`owner_grants` mark, `_deny_follows_chat_mode`, and how often a
  caller without that authority steered it, `LateApprovals.note_redirected`): the same call made
  again walks the whole ladder first and takes the yes in place of a card, once, within
  `LATE_ANSWER_TTL_SECS` (1 h) of the click. A yes to a deny rule counts only while that rule
  may still be overridden (`child_deny_override.offered_key`). A call can meet more than one
  card: the yeses it had by then wait on the open one (`_Card.earlier`), come back with a yes to
  it, each with its own hour, and end with a no or an expiry. A yes a mode gave by being turned on, or one
  for the session on another card, is not kept: it answers the call made again itself. A yes to
  a call that creates a file, when one was made there while the card was open, is told with
  that, as in a chat (`deferred_approvals.files_made_since`): by the next prompt alone, and the
  yes waits for it. A call approved by any other route closes its card and drops its yes. A
  no to a call, at once or late, ends every yes kept for it, whatever that card asked for; a
  card that expires ends none. A call Kiro Agent flagged follows the chat's rule for it
  ([security](security.md), Approve for me): its open card answers the call however it comes
  again, and no grant or verdict runs it meanwhile (`LateApprovals.flagged_card_waits`); its
  card takes the place of an open one that did not say so, and drops the yes such a card got;
  and its yes also answers the same call unflagged, once. Its deny-rule card counts for that
  one call (`child_deny_override`).
- The call made again after a late approval is the turn its first ask was counted as
  (`LateApprovals.counted`, once for each approved card, by the call's first request: KAS
  asks for a command and then for its folder), so a run at its `max_turns` still
  makes it. A repeat while the card is open, and one after a no, count as any other call.
- A run keeps at most `LATE_ANSWERS_MAX` cards, yeses and answers to tell, and the yeses of
  an open call until its result. A run that is full waits a new card out.
- A turn that ended well is followed by the open cards (`turn_support.late_answer`, after the
  Stop hooks and the run's background jobs): the run waits there with `_awaiting_approval` set,
  and each answer, a no and an expiry included, is its next prompt. What the run says to it
  goes below the earlier text under `LateApprovals.heading` ("Update after the approval card
  closed (the text above is from before):"): the first part says that the call has not run, and the result holds both. A yes told in the turn and
  not used is told once more. A run over its credit budget waits for none. The agent that
  started the run gets its result after that wait, so it still waits for the last card, for up
  to that card's window. The ended prompt's usage row is written before the wait,
  and before the wait for background jobs while a card is open. A gateway restart
  drops the open cards: a run that is resumed is told so and asks again
  (`subagent_restart_resume.RESUME_TASK`), and
  one that is not reports to its parent as any run a restart cut.
- A Stop, a reap, a deadline or any other end of the execution closes the run's open cards and
  forgets its yeses (`_run_impl`); a Slack card then reads "Closed", without buttons, and
  the dashboard's is retired as expired: nobody's no is recorded.

A call that cannot be told from another (a native child's, one whose arguments the harness did
not state whole, one that acts on a screen Crew cannot name, a Claude shell command:
`deferred_approvals.agents_call_key`) keeps the whole wait.
Pinned by `test_late_approvals.py`.

**The mode the run follows.** Beside that ladder, `Policy.mode`
(`answering_mode.of_run`) reads on each request the mode of what the run's spawn
tree started from. `answering_mode.run_takes_mode` says whether any may answer: under a
dashboard chat only for a run that follows the chat's mode
(`SubagentInfo._deny_follows_chat_mode`, read once when the run is admitted), and never
for a run an app started itself. A run under a scheduled job follows the job, whoever made
it. The spawn, continue,
follow-up and retry routes set it around the call that starts the run
(`deny_override.spawn_mode`), from who asked: a spawn or a continuation follows when the
turn that asked for it does, whichever turn started the conversation; a follow-up when
every queued message's asker does (`continuation.QueuedFollowUp`), the owner's own
dashboard keeping what the run has; a retry when the failed run did and the owner, or a
turn that follows, asks for it. A run that waits in the queue keeps it
(`SubagentManager.carry_spawn_follows`). No record says which turn asked, so a run a
restart resumes follows none.

Approve for me is a second, stricter flag kept beside that one
(`SubagentInfo._approve_for_me`): the same routes set it only where the mode answers the
turn that asks (`approve_for_me.asking_turn_holds`), so a wake-up, a cron delivery or a
sub-agent's completion, which follow Trust, start runs that ask. A run that follows passes
it on to a run it starts. An interrupting steer from a turn the mode does not answer ends
it for the run once its text is handed over (`steer_run`'s `before_delivery`); the owner's
own steer in the dashboard keeps it. A follow-up the owner writes there follows as the run
does when it is sent, so such a steer ends it for that too. Neither a steer nor a follow-up
gives it back, also when it waited while another one ended the mode. What it answers is in [security](security.md), "KAS approve-for-me".

| Sub-agent of a chat on Approve for me | What it does |
|---|---|
| One that a turn of the owner starts with `spawn_run`, and one that it starts in turn | Follows the mode |
| One that Kiro Agent runs itself inside the chat's turn | Runs in the chat's own session and mode |
| One that a Bot's chat starts on a turn of the owner | Follows the mode; a start that a limit of the Bot holds asks |
| One that a wake-up, another sub-agent's result, a dashboard card's reply, an app or a messaging channel starts | Asks |
| One under a scheduled job | Follows the job, never this mode |
| A step of a workflow, and one that a step starts | Asks |
| One that goes on with a conversation another session started | Asks |
| One that a gateway restart resumes | Asks for its calls |
| A worker of a conductor or of a Bot | Is a chat with a mode of its own |

The mode is then that chat's YOLO or Trust, or, under a
cron or a channel conversation, a live gateway YOLO, else Trust while the run holds the
`"auto"` its parent stored (`_parent_auto_lineage` keeps it where the spawn's own
`approval_mode` or `auto_approve_subagent_tools` would grant the run without it). It
answers what that mode answers in the chat: a first
use of the AWS access tool, a held Bot limit under YOLO, and a request whose security
context is absent (below). `Policy.session_kinds` carries what the chat's person
already allowed for the session (`dashboard/session_approvals.py`), so a sub-agent
does not ask again about a held limit, a cloud service or a deny-rule family the
chat allowed. A command that an unlocked deny rule refuses and a held limit covers asks
for both: on the rule's one card under Trust, else on a card each; where nobody can
answer, it is refused (`tool_permission._deny_rule_pass`). The gateway's approver sees the run's parent session and not the run, so
each ask carries the same answer (`deny_override.asking_for_run`): for any other run it
keeps those asks, and takes the gateway's YOLO and the chat's Trust for ordinary calls
alone. The table, and a deny rule's pass and card, are in
[security](security.md), "What Trust and YOLO ask, in every kind of session" and "A
person's in-session override".

`parent_policy` is resolved once when `_run_inner` starts, using this chain:
1. Read from parent session via `get_approval_policy(parent_session_key)`. A
   `subagent:` parent on its own parent's shared runtime has no stored session:
   `turn_session.approval_policy_of` then reads `"auto"` only while that run is
   live, is shared (`_session_sharing`), and its recorded lineage is non-empty,
   starts at a non-`subagent:` key and has no key revoked since. A
   sub-agent's own grant is not passed on to its spawns or their tool calls: that
   covers a lineage of `()` (from `approval_mode`, yolo or a setting, even when
   the root's Trust also applied) and a lineage starting at a `subagent:` key. A
   continuation (`conversation_key` set) from a session other than the one that
   started the conversation keeps that `"auto"` only when that founder also reads
   `"auto"`. The founder is the `parent_session` of the first run, found by
   following each run record's `conversation_key` back, since a continuation can
   name an earlier continuation's own id. Otherwise that `"auto"` is dropped, the
   chain continues, and rung 4 is asked under the founder's key when the parent read
   `"auto"` (the founder's Trust decides; its tab gets the prompt), and under no
   key when it did not (the approvals feed): a tab's Trust can sit on the slot
   without reaching `approval_policy`, as a scoped grant does, and rung 4 honours
   it for the key it is asked under. A founder with no live session, or none at
   all, withholds this grant.
2. If empty and the spawn carried `approval_mode="auto"` → `"auto"`, unless the approval-mode policy denies `trust` (`session_mode_permitted("trust")`)
3. If empty and YOLO mode active → `"auto"`
4. If still empty and the cached `KiroCrewConfig.agent.approval_mode` (snapshotted at `SubagentManager` init) is `"auto"` and the approval-mode policy permits `trust` → `"auto"`, but **only when the subagent has no parent session key or its parent session is gone** (`has_session(...) is False`, audited `subagent.config_policy_fallback` with `no_parent` / `parent_gc`). A live parent whose session carries no policy, or a store error, is denied that fallback (`reason=parent_alive_or_store_error`). So is an open dashboard chat with no live session whose own mode asks (`reason=parent_chat_open`), below.
5. If still empty and `hooks.auto_approve_subagent_tools` is set → `"auto"`

Step 4 ensures parentless and orphaned subagents (e.g. cron jobs) respect the user's
global approval mode instead of falling through to interactive approval, without
widening a live parent that chose no policy.

**An open chat with no live session.** A dashboard chat has none after a gateway restart
and before its first turn, but its slot still holds its approval mode. Step 4 reads it
through `slot_approval_seed.open_chat_policy`, which answers what the chat's next turn
would store. Under Normal, Trust reads or Approve for me that is nothing, so the run is
denied the global mode and its calls ask, as they do under the live session (under
Approve for me, those the engine's verdict does not answer). A
continuation in an open chat on Trust is denied it too where the open chat that started
the conversation asks, and its prompts are asked under that chat, as there. A Bot's
session that has had no turn since the restart takes its Profile's mode first. This only
withholds: under Trust or YOLO, and for every other parent with no live session (a
scheduled job, a channel conversation, a closed or deleted chat), the global mode
answers. Pinned by `test/test_subagent_open_chat_mode.py`; decided
in [2026-12-28](../../decisions/2026-12-28-a-sub-agent-asks-by-its-open-chats-own-mode-after-a-restart.md).

**A sub-agent of a sub-agent.** A sub-agent on its parent's shared runtime has no session
of its own. For its own sub-agents step 4 reads the open chat the chain started from
(`SubagentInfo.root_session_key`, `turn_session._chain_chat_asks`). Where that is a
person's chat (`deny_override.slot_takes_chat_mode`) whose own mode asks, the run is denied
the global mode and its prompts are asked under the chat, as its direct sub-agent's are:
the card shows there, and a Trust that expires answers only the calls made while it lasts.
Under the chat's Trust or YOLO, and for a chain that leads to no such chat, nothing
changes. That holds for a continued conversation too: the check of the chat that started it,
above, is for a direct sub-agent only, and a nested run under Trust shows no card for it, as
before. Decided in
[2026-12-28](../../decisions/2026-12-28-a-sub-agent-of-a-sub-agent-asks-by-the-mode-of-the-open-chat-it-started-from.md).

**Revoked parent trust.** A person revoking the parent's trust (the dashboard
toggle, the yolo override's expiry clearing an inherited `"auto"`, a channel's
trust revoke) writes the parent session's stored policy off `"auto"`. The
session store stamps that write per key (`approval_revocation`, from one clock,
bucketed like the ownership generation so a Slack key's two spellings share it;
a write to an evicted key is stamped too) and drops the stamp on the next
`"auto"` write, so an outstanding revocation outlives the session. The stamp is
written after the policy and a starting child reads it before the policy, so a
revocation racing the start is in one of the two. When step 1 reads `"auto"`,
the run records its lineage (`SubagentInfo._approval_lineage`): the parent key
with its stamp, after the pairs the parent's run recorded when the parent is
itself a sub-agent, because a root's revocation never touches the `"auto"` a
child's own session was created with. On every tool request `ParentPolicyAuto`
asks `turn_session.parent_trust_revoked`, which withholds the grant while any
key of the lineage has an outstanding stamp it did not have at the start, or
refuses its stored `"auto"` now (`chat_yolo.refuses_auto`), so a continuation is
held to the chat that continued it as well as its founder; a spawn the run asks
for loses the grant on the same `refuses_auto` veto
(`turn_session.approval_policy_of`). The request then takes rungs 4–5 like any
request without the grant. A re-trust
gives it back, so the yolo ceiling's suspend-and-restore around a governance
read withholds it only for that read, and an eviction moves no stamp. A stored
`"auto"` on a `subagent:` key whose run holds no `"auto"` itself (its lineage is
`None`, as for a continuation started after the revoke) is the value that
session was created with, not trust, and the chain continues at step 2; with no
run left in `_agents` to read, the parent key alone is recorded. A continuation
whose `"auto"` also rests on its founder records the founder's lineage the same
way (stamp before policy), so revoking the founder reaches it too; a `subagent:`
founder whose run holds no `"auto"` withholds the grant as one without `"auto"`
does.
The fallbacks of steps 2–5 record an empty lineage: they are not a parent's
trust, and are not re-checked (see the `is_yolo()` note below). A stored
`"auto"` records one too when the spawn's own `approval_mode` or
`auto_approve_subagent_tools` would grant the run without it; yolo does not,
since its expiry is one of the revocations above.

**Child-fidelity gate.** A child-origin permission event whose SECURITY context
is absent (`AcpEvent.child_low_fidelity`: structured params never reached the
tool_call cache, unresolved shell classification, or a shell without a
recoverable command) skips steps 2–3 and is handed to the interactive callback
with an "UNVERIFIED child request" annotation (headless: rejected), because
every field a shortcut would judge is agent-authored. Two carve-outs. While the chat
or job the run follows is on Trust or YOLO (`Policy.mode`), step 3 stands for any such
request, since a mode reads nothing of it. And when the
event's canonical MCP identity IS verified (`child_mcp_identity_trusted` — the
`_meta.kiro` server/tool pair resolved from the tool_call cache, carrying the
explicit `mcp_identity_trusted` provenance flag those cache hits set, resolved
non-shell; the shape a remote MCP server produces by streaming empty
`rawInput`), two grants still stand. The **unconditional** `parent_policy == "auto"` grant still
auto-approves — the call site reads the hoisted
`AcpEvent.child_unconditional_grant_eligible` property: its decision consumes
no agent-authored event data, only the
arguments remain unverified. For such a child it is tried BEFORE the hook's
grant. The hook's identity-keyed grant (`ToolHookResult.identity_grant`: the
app-own-server or app-own-tools rule, or an `auto_approve_tools` pattern matched against
`@server/tool`) also stands, audited as `hook_identity_auto_approve`, because its
matched input is that same verified identity. Every other hook auto-approve
(title-pattern-matched) and every content-matching path stay fail-closed on the
composite fidelity, and no program name is vouched for. An approver that raises
on such a request counts as its rejection.

**Answering.** The audit row is written before any wire I/O for a refusal, and
after the wire answered for an approval (an approval the transport floor turns
into a rejection is audited as `rejected_transport_floor`). A HOST refusal (the
spec hooks, a hook deny, the fail-closed child answer, deny by default) steers
the in-band deny notice before the reject; an approver's no, and the reject that
precedes a `turn_limit` / `child_escalation_limit` / `stopped` bail, stay bare. A
run that is being stopped (`_reap_started`, `user_stopped` or `reaped`) bails
every request as `stopped`, so no grant, gate hit or person can approve a tool
after a Stop: the run reads the stop when it reads the request, and the ladder
reads the same predicate (`Policy.stopping`) live before its first stage, before
it asks a person, and at the commit point of an approval, with no await between
that read and the wire. A stop that lands in any await on the way (the
diagnostics write, the `subagent_tool` event, the spec hooks, the gate, a
person's wait) is caught at the next read. The approval hands the same predicate
to the ACP transport (`withdraw_if`), which reads it again after the security
floor's thread hop and under the stdin write lock right before the allow is
written, so a stop that lands in the transport's own awaits writes no allow and
the request is bailed as `stopped` too. The stop bail ends the run there, as
the limit bails do: the loop breaks, and the stream's own ending arms record the
stop (the reap's ending under a reap in flight, the neutral stop otherwise). A
person's no that a stop's cancel caused reads on, so a stream the stop tore down
still ends at its next read, as before. A refusal row
the audit cannot write is logged and the request is still answered; an approver
that raises outside the fidelity gate, or a cancelled wait, leaves the request to
the run's teardown. An approved
backend-child escalation counts in `tool_count`, and every refusal of a backend
child's request is one point of `kirocrew.acp.child_permission.denied`. The
ladder's stages, its answering sequence, the shared adapters and this surface's
SEL row vocabulary (`SubagentRows`) live in `tool_permission.py`; which stages
the subagent runs and in which order live in `_permission_policy`, and what reads
or moves this run's own state (the approval prompt's wait flag and crew-log
pair, the log lines, the counter, `tool_count`) lives beside it in `run.py`.

**A turn that ends on a host refusal resumes.** Two backends end the turn on the
reject itself, so no steer reaches the model: codex aborts it (`cancelled`), and
opencode closes the call with its stock "user rejected permission" text and ends
it `end_turn` with nothing after it. The run then withholds that ending and sends
`deny_notice.build_refused_turn_resume_prompt` (the redacted notice, plus the fact
that the turn was stopped) as the next prompt on the same session, at most
`REFUSED_TURN_RESUME_MAX` times per run (`subagent_manager/run_turn.py`). The clean
ending resumes only on a harness whose session capability
`ends_turn_on_permission_reject` is true, which is opencode alone
(`agent_sdk/capabilities.py`; other harnesses and an unknown backend go on after a
reject, so their clean ending is the model's own), and
only when the model wrote no text and made no new tool call after the latest
refusal; a
turn the model went on with, a person's no in the same attempt, and a stop, reap
or shutdown end as they ended. Pinned by `test_subagent_refused_turn_resume.py`.

The `is_yolo()` read behind `parent_policy` happens once, at `_run_inner` start, so a
YOLO turned off mid-execution ends that grant with the next subagent run. One turned
on reaches the current run's remaining tools: the approval callback reads YOLO on each
request.

### `snapshot_teardown_children(parent_session_key) -> (agent_id, ...)`
The SELECTION half of a parent-end teardown, and synchronous on purpose: the
session lifecycle calls it while it still holds the registry lock, in the same
hold as the pop that retires the key. Every await after that point is a window in
which a cold start can register a SUCCESSOR under the same key, so an answer
computed later can name the successor's runs. Returns the live and the queued runs
both — a queued run's stagger timer would otherwise start work for a parent that
is gone. Beside the selection it opens the snapshot's FENCE (`note_teardown_snapshot`,
kept per key at the latest snapshot in `_teardown_store_fences`): from then on every
row the store accepts for this key is recorded in it, by `taskq_accept_record` before
the row is written. The cancel takes it (`take_teardown_snapshot`) to sweep the rows no
selection can name, and it keeps recording (`_teardown_store_sweeps`) until that
cancel returns. A recycle takes no snapshot, so it opens no fence and its children's
rows are left to the resumed conversation.

What it MARKS is wider than what it returns, and the two questions are different:
the return value is what to cancel, the mark is whose delivery to drop. A run that is
`done` but whose outcome has not reached the parent has nothing to cancel and everything
to gate. Selecting on "not done" alone left that class free to inject, and the injector
resolves the parent key through the session registry and CREATES a session when none is
live, so the delivery rebuilt the conversation the teardown had just taken down.
The rows a Stop all batch is still cancelling for this parent are the second class of
that kind: in neither `_queue` nor `_agents` until the batch reports them, and past the
store sweep once its cancel lands, so the mark takes them from `_batched_stop_parents`
(see `cancel_for_parent`) and the return value leaves them to the batch.
A run parked on its spawn-approval prompt and never started (`_exec_started is None`)
is the third class: it is marked, so its delivery is gated, but neither cancelled nor
returned. Cancelling it would answer a decision a person was asked for (the approval
then reads "not found or expired"), so the prompt keeps its own approve/reject; if it is
approved later, the result goes to the run's own file and tombstone, not into the
retired conversation. A run that has started and is parked on a later approval is live
work and is returned for cancellation.

"Has the outcome reached the parent" is asked through `delivery_is_parked`, which reads
one declared table, `DELIVERY_ROUTING_FIELDS`. The table is enumerated from the PRODUCING
side: every `SubagentInfo` attribute written by the modules that own terminal-outcome
routing (`subagent_manager/terminal.py`, `subagent_manager/waves.py`,
`subagent_manager/cancellation.py`, and the gateway's completion consumer in
`slack/gateway_runtime/subagent_wiring.py`, `subagent_report.py`,
`subagent_injection.py` and `runtime_charge.py`), classified as `PARKS_WHEN_SET`,
`PARKS_WHEN_UNSET` or `NOT_DELIVERY_STATE`.

That direction matters because the question has five representations, not one, and reading
them off failures found one per round:

| state | what parks |
|---|---|
| `_reported_to_parent` | falsy — its own report never returned. The only positive evidence, which is why it reads the other way round |
| `_digest_held` | the gateway held this member's injection for the wave digest (the restart-safety contract the run loop reads) |
| `_digest_held_at` | the same hold's timestamp, kept separate because the hold-deadline sweep must not mutate the flag; a `time.monotonic()` reading, aged against the reaper's monotonic `now` so a wall-clock step neither forces a partial digest out nor holds one past `DIGEST_HOLD_SECS` |
| `_digest_settle_deliveries` | non-empty — `SubagentDelivery` snapshots of other runs' deliveries are parked ON this record |
| `_delivery_queued` | the announce sits in the parent's slot queue until a turn drains it |

`_digest_flush_only` is classified as not-a-parked-state: it marks the synthetic record
`force_digest_flush` builds, which is a CARRIER of a future injection with a fresh id, so
an id-keyed gate can never recognise it — that path is disarmed at its source in
`_expired_digest_holds` instead.

The union is deliberately conservative. Reading "parked" for a run whose delivery did land
costs nothing, because the gate only skips an injection and a delivered run does not inject
again; reading "landed" for a parked one rebuilds a retired conversation.

`test_the_delivery_parked_states_are_enumerated_from_the_producers` recomputes the write
set from those modules' AST and fails when it stops matching the table, so a new
parked state cannot be added by a producer without a teardown rule. A companion test drives
each rule in the table on its own, so a classification nothing reads cannot go unchecked.

The desktop agent's one Stop uses the same gate and the same disarming of follow-ups with no
parent that ends (`subagent_manager/spawn_tree.py`, `TreeStop`; see `computer-use.md`, "The run
and its helpers"): it owns the ids of a chat's spawn tree taken at the press, stops those and drops each report of them, the tab
route's too, which asks the gate again once it has waited for the tab's turn.

### `cancel_for_teardown(agent_ids) -> stopped`
The CANCELLATION half. Takes ids rather than a parent key, because a key would be
re-resolved here and that is the defect the snapshot exists to avoid. Every id is
added to the manager's `_teardown_cancelled_ids` set before anything is stopped (a
queued run has no `_agents` row to carry a flag, and the delivery gate reads the set).
Each run has its stop cause and origin written on it
(`_reap_reason = "parent_end"`, `_stop_origin = "parent conversation ended (<verb>)"`,
which `cancel` carries into the reap and the tombstone — see the Terminal-State Contract)
and is then stopped through the ordinary `cancel` machinery; no second reap path
exists and one would drift. The one `parent-end teardown: verb=… key=… snapshot_ids=…`
audit line is logged at **WARNING when the snapshot names work to discard** (INFO for a
childless parent end): the gateway log's default level is WARNING, and at INFO the only
record of an action that discards live work was invisible in every field report of it. A queued run's store phase
goes through `taskq_cancel_queued_async`, which is `taskq_cancel_queued` handed whole to
`store.run` rather than a second copy of its transaction — one hop onto the writer
thread, and the race-safety argument (the state test and the cancel sharing one
`only_from` under the generation the read returned) is the same code rather than the same
intent restated.

**A claimed row is left to its claimer, and the parent end is recorded on its run
folder.** The store refuses to cancel a row that is claimed but not started
(`allow_admitted=False`), and the teardown does not reap it through the live path either.
The claimer (`claim_and_start`) reads the teardown mark after its claim and again after
its start write, and cancels a marked row under the claim's generation instead of starting
it. The mark lives in memory and ages out, so the teardown also writes a `parent_end`
tombstone on that row's run folder (`subagent_manager/parent_end_record.py`), and a claimer
whose cancel cannot reach the store writes one when it retains the claim. The record names
the claim's generation as `taskq_attempt` and the outcome `stopped`. The run folder is the
row id's, so a row claimed again keeps the tombstone of an earlier attempt, such as the
restart that stopped a recovered row's run or the failure before a retry. The record
replaces a tombstone that names no attempt or another one, and keeps its
`leaked_process` mark. A tombstone that names the claim's attempt is the run's own
ending: the create is exclusive, so that tombstone stays, and the refused record is
logged. A `parent_end` tombstone that names the claim's attempt is this record, which
the teardown wrote before the claimer's cancel failed, so the claimer's write and each
retained-claim retry count it as recorded and log nothing. A `gateway_restart` write that
lands after the parent end, such as an owed orphan notice's drain, keeps the
`parent_end` cause (`subagent_persistence_tombstones.py`). The boot reconcile's artifact probe maps the
tombstone to `STOPPED`, which settles the row `cancelled` in the active pass and in the
queued pass, as a queued-stop marker does. The queued pass matters when the claimer is
cancelled before its start: `_claim_or_release_on_cancel` gives the claim back to `queued`
after the teardown wrote the record. The retained-claim retry reads the tombstone before it takes the claim,
so the row is cancelled after a restart or after the mark has aged out. The reaper's
tombstone pruner keeps a `parent_end` tombstone past its window while the row is not
terminal (`_refusal_tombstone_unsettled`, as for a refusal or queued-stop tombstone), so
the record lasts as long as the row it stands for (`test_taskq_parent_end_tombstone.py`).

### `close_live_shared_sessions(agent_ids) -> closed`
The parent end's backstop on a process several chats hold. After its bounded wait
on `cancel_for_teardown` (`_CHILD_CANCEL_TIMEOUT_SECS`, 20 s), the parent end
(`session_lifecycle_parts/parent_end.py`) runs this in the background with the
same snapshot ids. It closes the session of each named run that is still live
(not `done`, not `_ending_claimed`, and not already being reaped, `_reap_started`, whose reap owns the close) and sits on a shared process
(`_session_sharing` with a `_shared_provider`): the same close the reaper's
session-sharing arm does. The process, its other sessions and their runs are
not touched. After a clean cancel every named run is done, so it closes
nothing. It exists because the runtime release that backs the cancel up is
refused while another chat still holds the process, and a run whose cancel
raised or hung would otherwise keep its session, its copy of the user servers
and its seat until the run ends, its parent or a person stops it, its credit
budget (`agent.subagent_max_credits`) stops it, or `agent.subagent_timeout_secs`
when one is set. The rule: on a process
several chats hold, a leaving chat's children are ended by session, never by
process. Tests: `test/test_pooled_chat_subagents.py` (a cancel that raises,
a cancel past the bound).

### Dashboard Stop and subagent UI

Stop ends the parent turn but leaves its subagents running: Stop is a
turn-level verb and **Stop all** is the process-level one. The frontend reads
the existing `stop_event` card for this. When a slot's card settles as
`stopped`, `force_stopped` or `stop_failed_reset` (the cancel timed out and
the slot was hard-reset, which also ends the parent turn), every active
subagent card in that slot gets `parentStopped = true` and a dimmed "Parent
stopped, still running" label, and the header histogram counts them. A
`stopping` or `stop_declined_compacting` card leaves the cards alone, because
the parent was not stopped. A new parent turn on the slot lifts the mark, and a reconnect
snapshot keeps it. Stop all stays reachable, so the user can still kill the
processes.

| Caller | Marks subagent cards? | Kills processes? |
|--------|-----------------------|------------------|
| Any Stop through `stop_slot_turn` (it opens the card) | yes, once its card settles as stopped | no |

**After a person's Stop, the tab's sub-agent reports wait for its next turn.** A Stop
on the stop route (`POST /api/chat/slots/{slot}/stop`) without an app token holds the
tab (`dashboard/stop_report_hold.py`), on a running or an idle slot, the same press that
holds a Bot thread (`mate_thread_wakes.hold_after_stop`). A Stop a compaction declined,
or one that raised before it moved the slot's stop state, holds nothing and leaves the
queue in its order. The Stop sets aside every report already queued, and tells open
dashboards the queue changed; the tab route
(`_route_subagent_to_tab`) sets aside each report that arrives while the tab is held,
and takes a turn its drain starts as the report's only when the drain started that
entry (`_STARTED_QUEUE_IDS`); the queue drain
(`_start_next_queued_turn`) sets aside again at its top. A report is a
`subagent_completion` entry or a recovery that replays one (`_replays_completion`),
except a recovery the replay ledger tracks: a Stop that moves the stop count revokes
that one at the drain. An armed fan-out synthesis stays armed but does not fire: the fire site, its
outage re-check and a synthesis task already launched refuse while the tab is held (that
task still drains a message queued meanwhile), and the activity list, the wake check and
the idle-compaction check do not count it. The wake check (`background_wake_pending`)
does not count the tab's running children either, so the stopped turn's `chat_done` does
not read as `continuing`. So a finishing child starts no
parent turn and cannot start the next wave. A message queued behind a held report runs,
and the queue's readers (queue depth, session status, Resume, Fresh start) do not see a
held report. A child the blocking spawn tool already returned inline is settled where it
waits (`_settle_collected_on_slot`). The next turn that is not a re-run ends the hold at
the dispatch gate, beside the Bot thread's own hold, and so does a Continue, whoever
sends it. A turn the Stop landed on before its dispatch ends at the stop gate first, so
it does not end the hold. The held reports go back to the head of the queue, and that
turn's end delivers them, and fires the synthesis, as any turn end does. After that, a
child still running reports as it would without a Stop, as a Bot thread's worker does
once its hold ends. A `/clear` turn is not handed them. A conversation discard drops
them and the synthesis they armed, and settles their delivery as a drained queue's
(`settle_drained_subagent_notices`); the hold stays for the next turn, so a child of
the dropped conversation that reports later starts no turn either: it is held, and the
next turn's end delivers it into the fresh conversation. That holds whichever
way the discard lands (the deferred discard of `/clear`, Fresh start and
`reset_conversation`; a native clear the session confirms; the `reset-conversation`
route without replay). A rewind takes the reports of the suffix it cuts, queued or held
when it began, wherever they are by its commit. An app's `discard_queued` drops them
with its queue and settles their delivery, and a queued report's, the same way (with no running loop or manager
the next start announces those runs). A tab bound to another session since the Stop (a channel, cron or
workflow binding) ends its hold at the next drain, report or turn there
(`end_if_rebound`): what was held is dropped, settled, since it was the dashboard
session's, and the bound session's own reports run as they would without a Stop. A
report ends it before it arms its batch's synthesis. Until then nothing the hold kept
fires in either session. A hard kill's queue
discard does not take them: they stay held for the next turn. They live in memory, so
`quiescence` counts them, and a synthesis the hold keeps armed, as queued messages, as
it counts a paused crew's send, until their delivery is settled (on a tab bound since
the Stop too), and the idle sweep does not archive a tab that holds them. Past
`MAX_LIVE_QUEUE_ENTRIES` held reports, or `HELD_REPORTS_MAX_BYTES` of them
(each whole entry, measured as the saved queue measures one), the hold ends and they queue as
before. The
children keep running. A tab bound to another session (`linked_session_key`: a channel
thread, a cron or workflow run) is not held, because that session's turns can start on
its own path. An app token's Stop, `session_stop`, the Crew board's Stop, a code
channel's Stop and a parent with no tab are not held either.

**After the snapshot's ids, the store rows accepted before the snapshot.** A row held
only by the store — a memory-deferred spawn, or one waiting past the window — is in
neither the queue nor `_agents`, so no snapshot names it, and left alone it would stay
queued for a conversation that has ended: it would count on the card ("1 waiting") under
a key that has moved on, and start into whatever the key serves next. So the cancel then
reads this parent's waiting rows through `taskq_pending_ids_for_async(…, include_window=True)`
and stops each one through the same per-id path (marked first, `allow_admitted=False`,
a queued-stop report with no injection), every one except the rows the snapshot's fence
recorded. So a row a successor under the same key queued after the snapshot is never
swept, even one accepted while the cancel runs, and a row the refill hydrated into the
window after the snapshot is swept like one on disk (the window's own rows are kept in
the read, since the teardown's `_unqueue` drops a window entry with its row). The read
leaves `admitted` rows out, where Stop all's includes them: the teardown refuses a
claimed-not-started row, so naming one would only mark it in the delivery gate and
count it in the audit line
(`test_queue_depth_reconcile_exits.py::test_a_parent_end_sweep_never_names_a_claimed_row`).
The fence orders by ACCEPT, never by `created_at`: a wall clock stepped back during the teardown
stamps the successor's row earlier than the retired conversation's, and a time cutoff
would sweep it. It runs after the
named runs are stopped, so it never delays a live reap behind a store read, and it logs
one `parent-end teardown: … store_rows=… store_ids=…` WARNING when it finds any. A store
it cannot read sweeps nothing yet (the snapshot's ids are already stopped): the teardown's
reading lets `TaskStoreUnavailable` propagate rather than answer "nothing to stop", which
would release the fence over rows nobody stopped (Stop all's reading, `cancel_for_parent`,
answers `[]` instead). The sweep is recorded as owed (`_teardown_sweeps_owed`) and its fence stays open, still recording and
still gating a max-wait expiry of the retired rows (`accepted_before_open_teardown`), and
each reaper sweep runs it again (`retry_owed_teardown_sweeps`, the same cancel with no
snapshot ids under the kept fence) until a read lands and the fence is released. The
first refusal warns; a refused retry logs at DEBUG. Pinned by
`test_subagent_queue_max_wait.py::TestARefusedTeardownSweepIsRetried`, and by
`test_queue_depth_reconcile_exits.py::test_after_each_exit_the_published_depth_equals_the_store_count`
(`parent_end`, `session_reset`),
`test_a_parent_end_stops_its_store_rows_without_reporting_them_home`, for a row the
refill windows between the snapshot and the sweep,
`test_a_parent_end_sweeps_a_row_the_refill_windowed_after_its_snapshot`, for a clock
stepped back mid-teardown,
`test_a_wall_clock_stepped_back_mid_teardown_never_sweeps_the_successors_row`, and for a
successor spawn during the cancel,
`test_a_successor_row_accepted_while_the_teardown_cancel_runs_is_spared`.

The mark is what separates this from `cancel_for_parent`. A user pressing Stop all
wants the outcome reported back into a conversation they are still looking at, and
`_on_done` resolves the parent key through the session registry and injects,
CREATING a session when none is live. At a parent end that would rebuild the
conversation the teardown just took down and seed it with a retired run's terminal
text, so `_report_terminal_impl` drops the injection for a marked run. The
`subagent_done` event still goes out, so a dashboard watching the card sees it end,
and the run's own result file and tombstone are unaffected.

The mark gates the FAILURE announce on the same grounds. `notify_injection_failed`
is the one choke point every undeliverable-report caller funnels through — the
`_on_done` timeout in `_report_terminal_impl` and the gateway's five injection
paths — and it queues a synthetic completion into the parent's dashboard slot for
the LLM to drain on that key's next turn. A queued notice therefore outlives the
conversation it describes: the next turn on the key belongs to whatever session the
key serves next, which would read a retired run's completion text as its own. So a
marked run announces nothing, and the gate sits in the choke point rather than at
the six callers, where it would have to be restated and could drift.
On the idle-tab path the caller is the drained turn's end, and it skips the
choke point when that turn's consumption cell reads consumed (see the
`_route_subagent_to_tab` row below).

The WAVE DIGEST needs more than the id gate, because its flush record is synthetic. A
member parks its siblings' announces on its own digest (`_digest_held_at`,
`_digest_settle_deliveries`), and when the hold ages out the reaper arms
`force_digest_flush`, which builds a fresh `SubagentInfo` with a new id and announces
through `_on_done` directly — an id-keyed gate can never recognise it, so it would
rebuild the retired parent's conversation minutes after the skip. Two guards close it at
the source: a suppressed report drops its own hold and marks the siblings it was holding,
and `_expired_digest_holds` skips a marked member so a batch of them produces no expiry
at all. The held siblings are marked, never tombstoned: their results reached no parent,
so restart orphan reconciliation must still be able to find them.

ACCEPTED RESIDUAL: the gate is in-memory, so it does not survive a restart. A run left
recoverable this way is found by the next start's reconciliation, which reads `result.txt`
and re-delivers — into whatever the key serves by then. The alternative is a durable
"do not deliver" mark in the run folder that `list_orphans` reads, and that is a worse
trade here: it converts a recoverable result into a discarded one on the strength of a
flag written by a process that has since died, and the failure it prevents (one stale
completion in a later conversation on the same key, after a gateway restart) is visible
and correctable, while a wrongly-marked result is silently lost. The `on_orphan_notify`
DM fallback is the honest channel for the same outcome and stays. Revisit if reconciliation
gains a durable notion of which conversation a result belongs to.

The gate set is bounded by AGE, never by count (`_AgingIdSet`, TTL
`_TEARDOWN_GATE_TTL_SECS`, one day against an `_ON_DONE_TIMEOUT` of twenty minutes plus
the digest hold). A capacity rule evicts by arrival order regardless of whether the run
can still announce, so one parent with more queued children than the capacity would drop
its own earliest ids while their reports were still being spawned — and those reports then
walk through the gate and rebuild the conversation the teardown took down. The lifetime is
not tied to the run's `_agents` record either: that record is popped while a run is still
tearing down (a dashboard "clear completed" does it), which is the same reason
`_teardown_gates` outlives those records. A read does not refresh an entry, or the TTL
would stop describing what is retained.

### RESIDUAL: what a parent end does NOT stop

A parent end arms its mark and takes its snapshot at the one synchronous point available:
inside the registry lock hold that retires the key. Anything already IN FLIGHT at that
instant sees neither. That leaves two halves, and they are the same defect at opposite ends
of the same window:

- **Admitted late may start.** A spawn between its row write and its registration is in
  neither the queue nor `_agents` — `spawn_async` persists the row and then re-enters
  `spawn` to register — so no selection can name it, and it starts into whatever the key
  serves next. A durable row held only by the store is outside this half when its
  `taskq_accept_record` ran before the snapshot: the snapshot's fence never recorded it,
  so the cancel's sweep stops it. A row is spared exactly when `taskq_accept_record`
  runs after `note_teardown_snapshot`, and that includes an accept from the RETIRED
  conversation still in flight at the snapshot (a `spawn_async` row write queued on the
  store's writer thread behind it), which the fence cannot tell from a successor's and
  spares. So is a row a `spawn_async` caller is still admitting. No clock is read, so a
  wall clock stepped back cannot make the sweep take a successor's row.
- **Reporting late may deliver.** A report that has already passed the delivery gate and
  is suspended inside `_on_done` is not stopped by marking its id afterwards. The injector
  resolves the parent through `get_or_create`, which CREATES a session when none is live,
  and never re-reads the mark — so it can rebuild the conversation the teardown just took
  down and seed it with the retired run's text. The cron route starts no session for a
  gone parent (below), but it still continues whatever live session the key holds.

Both are bounded by the run's own timeout. The delivery gate is a backstop for the FIRST
half only when the run was selected: a run the snapshot never named is never marked, and a
report already past the gate is not reached by marking it later.

Neither half is closed by another recheck at one end. Selecting more, or re-testing before
injecting, both need an await, and an await here cannot tell work belonging to the retired
conversation from work a successor under the same key has just started: a run registered
after the snapshot looks exactly like one the successor started, and a report resolving
its parent looks the same whichever conversation it belongs to. A durable row is the one
exception, because every accept is recorded against the snapshot's fence as it happens
and every conversation that held the key before the snapshot had ended by it; that record
is the whole of the store sweep's fence. The answer is one
identity every path can test, not a recheck per path — a conversation-incarnation counter
that does not exist. Without it, both halves stay this recorded residual.

What makes that unanswerable today is that the session layer has no counter for it.
`session_generation` reads `_ownership_generations`, which is an ALLOCATION-OWNERSHIP
counter: its own docstring says "every reservation publication/removal advances the
canonical key's counter", and `get_or_create` advances it twice per call — once taking
its allocation reservation token and once in `_remove_reservation_now` releasing it — with
no teardown in the path. `reset` advances it on a RECYCLE too, where the children are
guaranteed to survive. Fencing on it therefore refuses ordinary queued work rather than
successors' work, which is the opposite of the intent — so no fence is better than that
fence, and the residual is carried openly instead.

### `cancel_for_parent(parent_session_key) -> (running, queued)`
Stops every running agent and removes every not-yet-started stagger/concurrency
queue entry owned by one parent session. A `_resume_id` entry is NOT one of
those: it is a RESIDENT run asking for the lane slot it yielded back, filed
under that run's own `_preassigned_id` and its parent key, so it matches both
terms of the queued scan and is skipped there — exactly as the pump's grant
loop, the refill's lane census, the eviction, the child reserve,
`_conversation_busy` and the queue depth (`_window_depth`) all separate it out. The running sweep stops such a run instead, where its intact `_agents`
record still is: routing it through the queued-stop path publishes a synthetic
`queued=True` "never started" terminal OVER that record, so the coroutine keeps
executing, the parent is told the work never began, and `resume_grant` can never
return the slot because the record it reads is gone. Pinned by
`test_overload_integration_glue.py::test_stop_all_reaps_a_resident_resumed_run_it_never_treats_as_queued`
and `::test_stop_all_never_takes_the_queued_stop_path_for_a_claimable_resident_row`. Queue removal happens before the first
suspending await, so a scheduled drain cannot start work after the stop request.
The store pass (`taskq_pending_ids_for`) names every accepted row with no run
yet, the same set the queued count reads: claimable rows and `admitted` rows
nothing registered (a claim the pump is awaiting, or a retained one; a direct
`spawn_async` claim is still in `_admitting_ids`, which `taskq_excluded_ids`
leaves out of this pass). Stop all cancels such a row, and the claimer's
generation-fenced `admitted -> starting` write (step 5 of `spawn`) is then
refused, so a row stopped
between its claim and its start never starts. A claim retained after its
release could not reach the store holds a `starting` row with no run and no
claimer in flight; the pass names it too (the retained ids are read on the loop
and handed to the store read), the batched cancel accepts it as a retained
claim's row, and the retry then meets the stop's record and is refused. A row the pump registered while the store read was in flight is a
live run: the queued pass leaves it out of its cancel job and the running
sweep reaps it. A claimer whose start write was queued ahead of the cancel job
has moved the row to `starting` before the cancel lands; the cancel does not
accept that row, so the batch neither cancels nor reports it, and the run the
claimer registered is reaped and counted once, as running -- never a run the
cancel ends under it (counted once as queued, once as running). A row whose
start write lands before the pending read is `starting` and has no `_agents`
record yet, so neither pass reads it as unstarted: the running sweep also takes
this parent's rows whose start is in flight (`starting_claim_ids_for`, filed in
`_starting_claims` with their parent beside them) and stops each through
`cancel`, which joins the start and reaps the run it registered. The
queued-stop report never installs its synthetic record over a registered
run's `_agents` record, since every running sweep skips a `queued` record and
nothing would stop the run behind it, and it leaves what this process kept for
that run's start (`_forget_pending_start`: a memory-pressure hold the run may
still be waiting under) to the run's own start. Pinned by
`test_taskq_claim_start.py::test_stop_all_between_claim_and_start_keeps_the_row_stopped`,
`::test_a_row_registered_during_stop_alls_read_is_reaped_not_replaced`,
`::test_a_claim_resumed_between_stop_alls_post_and_answer_is_reaped_once`,
`::test_a_retained_claim_stop_all_cancelled_is_refused_on_retry`,
`::test_a_retained_starting_claim_is_stopped_and_refused_on_retry`,
`::test_a_single_stop_between_the_taken_start_and_registration_reaps_the_run`,
`::test_a_parent_cancel_cascade_reaps_a_child_whose_start_is_in_flight`,
`::test_stop_all_reaching_a_start_in_flight_after_its_pending_read_stops_the_run`,
`::test_a_claimer_cancelled_under_its_start_write_releases_the_row`,
`::test_a_reentry_refused_by_closed_admission_releases_the_start_to_retry_wait`,
`::test_a_release_outage_retains_the_claim_and_the_retry_registers_it`,
`::test_a_cancelled_claimer_retains_a_release_outage_unless_shutting_down`
and, for a cancel that reaches the row through the store alone,
`::test_a_store_only_cancel_between_claim_and_start_refuses_the_start` and
`::test_a_store_only_cancel_after_the_start_was_taken_cannot_end_an_unstarted_row`;
a queued stop that never replaces a registered record is pinned by
`test_taskq_admission_integration.py::test_a_queued_stop_never_replaces_a_registered_record`.
The rows' store cancels never run on the loop: a synchronous cancel there holds
it for the store's busy timeout, once per row, whenever the store is contended
(one measured Stop all froze the gateway for 10 s that way). Each pass
(the window's rows, then this parent's rows waiting outside it) queues ONE job
on the store's writer thread for all its rows (`taskq_post_cancel_queued` →
`taskq_cancel_queued_each`, which runs `taskq_cancel_queued` per row) and only
then drops the window entries. Both happen before the pass first awaits, and
the writer thread runs jobs in submission order, so a refill or claim queued
afterwards lands behind the cancels and finds the rows cancelled. With the pump
inline the job runs inline too, because there the pump's own store calls are
not ordered behind that thread. A refill fetch queued BEFORE the job can still
run first and read the rows as waiting, so the parent is held in
`_stopping_parents` across both passes and `_refill_apply` windows none of its
rows meanwhile: such a fetch can neither put back a row the stop is cancelling
nor window a store-only row the pending read would then skip. A pump pass that
ran under that fence windowed nothing of this parent's, so a row the parent
spawned after the passes read their ids could wait on disk beside a free slot;
releasing the fence schedules one more pump pass, on the next loop turn, after
the running sweep has taken its ids (pinned by
`test_queue_depth_reconcile.py::test_a_row_spawned_after_stop_alls_read_starts_once_the_stop_ends`).
The job is queued before the entries are dropped so that a post that raises leaves the window
whole. The answers are applied by a tracked task the
request awaits through a shield, so a request cancelled after the job was
queued still reports every row the job cancelled. A cancel that landed is the
row's terminal write, so its queued-stop report skips the settle's `finish`
(`row_settled`; it could only be refused) and keeps the propagation to a waiting
parent. The parent-end teardown and a single `cancel` pass the
same flag for the rows whose own cancel landed. A cancel that did not land
keeps the report's settle and, for a `persistent` row, starts
`taskq_settle_unlanded_cancel` (`_repost_unlanded_cancel`), shaped like the
refused-row settle (§ Memory, not a count cap, bounds concurrency) and sharing
its retry (`_retry_held_settle`): one tracked
store task retained under the row's id in `_pending_defers`, so the refill leaves
the row out, that retries the cancel until the store answers. It first writes
the queued-stop marker (`write_queued_stop_tombstone`, `cause="queued_stop"`,
the probe's `STOPPED`), which the boot reconcile settles a `queued` or `admitted`
row `cancelled` on; once that marker is confirmed and `_STATE_READ_ATTEMPTS` tries
were refused, the store holds the row out of every claim for `cancelled` and the
settle releases its awaiters; with no marker on disk the hold has no bound, as a
refusal's has not. With the off-loop pump off both run inline, once. A single
`cancel` of a queued row registers its
queued-stop record at once, which is what the claimer refuses, and its report
(the `gate` of `_report_queued_stop`) and its `True` wait on
`await_pending_defer` (pinned by `test_taskq_queued_stop_settle.py`). The
parent-end teardown gates its report the same way; its own answer reaches no one.
With the off-loop pump on, Stop all's applier (`cancel_queued` included) gates each
such row's report too, and a `cancel` that joined the batch answers once that gate
opens, as one that ran alone does. Stop all counts such a row only through the
dispatcher's bounded wait (`settled_within_bound`, which takes `await_pending_defer`
with `dispatch=True` for each such row): a row whose hold released counts, and one
past the bound is left out of the count and reported once its settle ends. The
bound is `_STATE_READ_ATTEMPTS` store tries per row, and every row's tries share the
store's one writer thread, so on a locked store the answer comes later the more
such rows there are. Stop all waits after its running sweep, so a refusing store
does not hold up the running runs' stop. The parent's `cancel_queued` answers True
for a row its stop took once that row's settle releases (the full hold, as a single
Stop's answer keeps), and waits only after it lets go of the parent's refill hold
(pinned by
`test_taskq_queued_stop_settle.py::test_a_single_cancel_queued_answers_true_only_once_its_row_is_cancelled`,
`::test_a_stop_all_whose_cancel_keeps_missing_counts_the_row_once_it_is_cancelled`,
`::test_a_stop_all_on_a_wedged_store_counts_the_row_on_its_marker`,
`::test_a_stop_all_past_the_read_bound_publishes_nothing_for_the_row` and
`::test_a_parent_end_whose_cancel_keeps_missing_reports_the_row_once_it_is_cancelled`).
The shutdown drain keeps every queued-stop report's marker when it
cancels that row's undelivered report, even when the marker's cause is unreadable;
it re-admits other runs to orphan recovery. Until the
applier has reported a row, that row is in neither `_queue` nor `_agents`, so
every id of the job is filed in `_batched_stops` for that span: the claimer
above joins it, and a single `cancel` of the row joins the batch's answer
instead of cancelling it on the loop. For a row whose window entry the batch
popped, a single cancel that did not join would land first and report the row,
and the batch, finding the row already cancelled, would re-post the cancel and
report it a second time (two `subagent_done`, two completions to the parent). A
store-only row is not reported twice that way, since the batch reports nothing
for a row it holds no entry for and whose cancel came back empty, but its single
cancel joins as well, so no cancel of a batched row runs a store call on the
loop. Each id is filed with its parent in `_batched_stop_parents` too, for a
third reader: a parent-end teardown's snapshot (`snapshot_teardown_children`)
reads only `_queue` and `_agents`, and once the batch's cancels land its store
sweep cannot name the rows either. The snapshot puts this parent's batched ids
in the delivery gate (`_teardown_cancelled_ids`) without returning them for
cancellation, so the batch still cancels and reports each row once, its
`subagent_done` still goes out, and nothing is injected into the conversation
that ended. The other
stops that cancel through the writer thread (a parent-end
teardown) can land their cancel ahead of the batch the same way, so the
queued-stop claim is also taken per ROW: `_report_queued_stop` reports nothing
for a row that already holds its finalized queued-stop record, and the batch
re-posts nothing for one but still counts it, since it took the row from the
window: Stop all's queued count does not depend on which stop reported the row
first. A second Stop that reaches a queued stop's terminal record before its report task runs joins a batched Stop all if one owns the row and otherwise answers not running, with no store call and no slot freed. Each report builds a fresh `SubagentInfo`, so the
record's own one-shot claim cannot see an earlier report of the row. A store that
closes under the batch (`TaskStore.close` cancels the queued job) reports
nothing: the rows stay `queued` on disk for the next start, their entries are
already gone, and a joined `cancel` returns False. Pinned by
`test_queue_depth_reconcile.py::test_a_single_cancel_during_stop_all_joins_the_batch_and_reports_once`,
`::test_a_single_cancel_joined_to_a_batch_that_never_answers_returns`,
`::test_a_teardown_cancel_queued_before_stop_all_reports_its_row_once`,
`::test_a_parent_end_during_stop_all_gates_the_batchs_reports`,
`::test_stop_all_over_store_only_rows_never_blocks_the_loop`,
`::test_stop_all_queues_its_cancels_and_drops_its_entries_before_it_suspends`,
`::test_a_refill_queued_before_stop_all_windows_none_of_the_parents_rows`,
`::test_a_stop_all_whose_post_raises_leaves_the_window_whole`,
`::test_stop_all_reposts_a_row_cancel_that_did_not_land`,
`::test_a_stop_all_cancelled_mid_batch_still_reports_every_row_it_cancelled`,
`::test_shutdown_during_stop_all_drains_the_reports_its_applier_spawns` (see
`cancel_all`) and
`::test_a_queued_stop_skips_the_settle_its_landed_cancel_already_wrote`.
Each removed queue entry emits a neutral stopped terminal record through the
normal completion consumer, which closes batch accounting instead of stranding a
wave. Those synthetic records remain marked as never started while their terminal
reports are pending, so bulk cancellation cannot rediscover them as running work.
Agents waiting on spawn approval are excluded; their approval card remains the
authority for approve/reject.

Wave close itself is decided by the completion consumer: a wave finishes when
its done-count reaches the total, or — for members that failed at spawn and can
never reach the consumer — when nothing is pending (`batch_members_pending`)
AND no member's terminal report is still in flight
(`batch_reports_in_flight`). A member counts as in flight from the moment
`info.done` flips — EVERY terminal done transition (the report machinery's,
the run's failure except-bodies, the in-run limit bails, the reaper's, and
spawn-rejection flips) arms a hold in the manager-level `_reports_in_flight`
registry in the same synchronous block; safe-announced synthetics arm
immediately before their announce — until the consumer lands its
done-count contribution (the consumer releases the hold in the same
synchronous block as the increment), because in that done-but-unreported
window `batch_members_pending` no longer counts the member while the
done-count does not include it either — without the in-flight hold, a sibling
completion landing in the window finalizes the wave early and the in-flight
report finalizes it a second time. The hold lives in the manager registry
rather than on the agent records because `_agents` membership is
operator-mutable: a clear-completed (`DELETE /api/spawn`) popping a
done-but-unreported member must not drop the hold mid-window. A report that
ends without ever reaching the consumer (injection timeout, announce failure,
cancellation) releases its hold through the report path's structural
`finally`, so the wave keeps its degraded a-sibling-can-close liveness instead
of stranding; if that degraded close never comes (no member left to complete),
the reaper's digest-hold sweep force-flushes the held results once the hold
deadline passes. Only the line that makes the done transition arms: a flip
site reached after another path recorded the ending (a run unwinding after its
reap reported, a spawn approval denied after a Stop) does not re-arm, because
that path armed at its own flip and its report may already have released the
hold, while the late site spawns no report for the claim it lost. The same
holds for the digest hold itself: a `DELETE /api/spawn` that pops a member the
gateway still holds for its chunk keeps it in `_dismissed_held_infos`, so the
hold-deadline sweep still ages it and the partial digest still leaves at the
deadline. A parent-end teardown's snapshot reads that map too, so a dismissed
held member is gated with the other undelivered children. Pruned once its chunk
fires or its parent's teardown gates it, and by `finalize_batch`.

The consumer's awaits on this path run BEFORE the member touches the wave
record: the off-loop `batch_members_pending` lookup (skipped when the member's
own count closes the wave) and, for a completion that may close the wave,
`wave_has_live_nested_spawns_async`. That second read counts a member's child
the task store holds outside the dispatch window (`taskq_overflow_async` per
member session key), which the synchronous `wave_has_live_nested_spawns` the
digest also consults cannot see; a True from either keeps the final chunk off
"This run is complete". From reading `_batch_progress` through
the hold-or-flush decision the consumer is synchronous, so a sibling can never
close the wave between a member writing its result line and that member
choosing how the line is delivered: the closing digest's settle set always
carries every member the digest names, and no member is left held with no
settler.

The dashboard exposes this through `POST /api/spawn/stop-all` with a validated
slot name. App tokens are denied before slot lookup because ownership of an app
slot does not imply ownership of its linked session; a request missing the
authentication middleware's app claim is denied on the same fail-closed path.
This bulk control remains a dashboard-only capability. The server resolves that
slot's effective session key, including channel-linked chats, rather than
accepting a client-supplied parent key. The in-chat Stop all control uses this
endpoint and remains available for queued-only waves. Each row it stops asks
for the depth in its queued-stop report; a queued pass that stopped none —
nothing was left, or it failed or was cancelled first — asks itself, before
any reap, so pressing it on a card whose count has gone stale repairs the card
even when there was nothing left to stop. A queued pass that raises ends the
call before the running sweep, and the request reports the failure: reaping
first would free slots the pump fills at once with the very rows the failed
pass did not reach. One row that fails does not stop the pass: a row whose
store cancel raised is still waiting (the store still holds it), so its window
entry goes back at the tail, where a refill would put it, the pass goes on and
then raises that failure; a row whose report raised was removed and counts as
stopped. Pinned by
`test_queue_depth_reconcile_reads.py::test_a_row_that_could_not_be_unqueued_fails_the_stop_and_reaps_nothing`.

### `cancel_queued(agent_id, parent_session_key, *, stop_origin="") -> bool`
The queued half of `cancel_for_parent` for ONE accepted, not-started spawn: the
same writer-thread store phase (`_stop_queued`) under the same refill hold
(`_stopping_parents`), so the row is neither windowed back nor started while its
cancel is in flight. True when the row was stopped; a row that registered as a
run meanwhile is the live path's and answers False with nothing stopped.
*stop_origin* is written onto the queued-stop report's record
(`SubagentInfo._stop_origin`), so the parent's completion event names who
stopped the run. Reached from `spawn_release` (REST
`POST /api/spawn/{id}/release`) on an id that `queued_run_async` names and that
is not resuming: the route answers `{"status": "cancelled"}`. It is the parent's
one control over a run the gate is holding, which otherwise keeps the parent
attached (`subagents_attached_async`), so a reload refuses until it starts.
Pinned by `test_spawn_release_queued.py`. `DELETE /api/spawn/{id}` on the same
id takes the same cancel before anything else and answers
`{"ok": true, "cancelled": true, "queued": true}`; the persisted-dismissal arm
below is for cards of FINISHED runs only, so without this a queued id was
answered 403 (an internal caller) or 404 (the owner) by a route whose `GET`
names it `queued`. A cancel that finds the row started meanwhile re-reads the
run and takes the live `cancel` path. Pinned by `test_spawn_delete_queued.py`.

### `cancel_all() -> None`
Cancels all running subagents, stops the reaper loop, and awaits their cleanup. Handles `CancelledError` gracefully — sessions released, count decremented.
The shielded terminal reports (`_report_tasks`) are then drained inside ONE
`_REPORT_DRAIN_TIMEOUT` budget, and the drain re-reads the set after each wait:
a drained task can start another (a Stop all's tracked applier spawns each row's
queued-stop report once its writer-thread job answers), so a report that joined
during the drain is waited for too, and one still pending at the deadline is a
straggler like the rest. Pinned by
`test_queue_depth_reconcile.py::test_shutdown_during_stop_all_drains_the_reports_its_applier_spawns`.

### `steer_run(agent_id, message) -> (ok, detail)` / `follow_up_run(agent_id, message) -> (ok, detail)`
Two delivery modes for `spawn_steer` (REST `POST /api/spawn/{id}/steer`, body `mode`: `"interrupt"` default / `"follow_up"`). `steer_run` injects into the RUNNING turn via the provider's `steer`, with a bounded startup-grace poll for a live run whose session has not registered yet. `follow_up_run` never interrupts: it queues the message on `SubagentInfo.pending_followups` and arms a one-per-run watcher (`_deliver_followups`, registered in the manager-owned `_followup_watchers` dict — NOT the global `_safe_fire` set — because a watcher can spawn a brand-new run and must therefore be reachable by `cancel_all()`, per the same containment contract as `_schedule_cancel_recovery`; `cancel_all` cancels watchers BEFORE the run tasks so none can dispatch into a shutting-down gateway, and the watcher re-checks `_shutting_down` before dispatch). The watcher waits for the run to complete (`info.done` AND its task popped from `_tasks`, so teardown is finished), then dispatches the whole queue as ONE `continue_conversation` on the run's own conversation, started in the run's `recorded_cwd(<run id>)`, read off the loop as the other async continuation callers do (messages joined in arrival order — three corrections cost one continuation, not three). Companion `_followup_watcher_parents` and `_followup_watcher_infos` maps retain the parent and exact run record independently of `_agents`; pending-work queries count each live parent-owned watcher, and parent-end cancellation can still reach an owner after completed-record eviction. The continuation is a normal new run on the same parent session, under the followed-up run's own `max_turns` (as a restart resume and a dashboard retry pass it; a run spawned with none keeps the configured default), so its result arrives as a separate completion event. A follow-up of a continuation run is dispatched by its conversation's root id, so it shares the root's busy check and claim, and passes `_settings_from=<followed-up run>` as a restart resume does: its launch settings (model, effort, silence and the rest of the launch record the continuation prelude reads) come from the followed-up run, not the root. OUTCOME-AWARE: a run the user explicitly STOPPED (`user_stopped`) suppresses dispatch (`followup_suppressed` audit) — resurrecting killed work is the opposite of "the correction can wait"; error/timeout terminals still dispatch (the continuation carries the conversation's context, so "fix what broke" is legitimate). Other undeliverable paths (user stop, watcher expiry, dispatch failure) announce a SYNTHETIC failure completion event through the normal `_on_done` path, because the spawn_steer reply promised the parent an event — `followup_expired`/`followup_failed`/`followup_suppressed` SEL audits alone would leave the parent blocked on an event that never comes. Deliberately a per-run poller, NOT a hook in `_run`'s 3-guard finalization: completion is reached from many terminal paths (normal/error/timeout/cancel-recovery/reaper) and a watcher observes the outcome without adding an obligation to any of them. Bounded everywhere: poll cadence 2s; the run's captured `timeout_secs` plus a 300s grace (`_FOLLOWUP_TEARDOWN_GRACE_SECS`); a run that captured no deadline is waited for as long as it runs, and once it is done its teardown gets the same grace, so a task entry that is never popped cannot keep the watcher; and residual `conversation_busy` after done gets a bounded retry. Typed refusals mirror steer: `not_found`, and `not_running` (use `spawn_continue` directly on a finished run). All three `not_running` refusals (`steer_run` on a finished run or one that finishes during the startup grace, and `follow_up_run`) come from `continuation._not_running`, which keeps the `not_running:` prefix the steer route matches to answer 409 `code: not_running` and names the call that works, `spawn_continue(conversation="<run id>", task=...)`; `follow_up_run` also answers `shutting_down` while the gateway is stopping. `steer_run` additionally answers `session_starting` when a live run's session has not registered within the startup grace, and `steer_unsupported` when the run's backend cannot guarantee a mid-turn steer (`provider.steer_needs_loss_recovery`, codex): the caller sends `mode="follow_up"` instead.
A non-owner's channel turn steering a live run whose `owner_grants_withheld` mark could not
be saved to its `state.json` is refused before anything is delivered, with 503
`code: owner_grants_unsaved` and `Retry-After`. A run whose `state.json` is not written yet
(a start waiting on approval) takes the mark in memory, and its session record saves it.

### Properties

**Run controls are scoped to the originating session, for every internal caller.**
`spawn_steer`, `spawn_release`, `spawn_status`, `spawn_continue` and the
`api_spawn_retry` and `api_spawn_delete` routes run behind `_spawn_scope_refusal`, and `spawn_list` filters by the
same predicate (`_run_belongs_to_caller`): the caller must be the run's
`parent_session_key`, or the run itself. This holds whatever memory store the
caller resolved to, and a caller with no `X-Session-Key` reaches only a run no
session started (a CLI run, whose record carries an empty parent). A run with no
managed state and no persisted record is owned by nobody and refused; an accepted
spawn that has not started yet (`queued_run_async`) is owned by its row's session
key; a
harness-native child (`native:*`) is owned by the dashboard slot tracking its card. KNOWN CONSEQUENCE in the pooled multiplexing shape
without caller injection: a kiro-cli process that multiplexes sessions
(`acp/runtime.py`) is session-unbound, and `mcp_core._post` sends no
`X-Session-Key` there unless `mcp_gateway.stub_servers` caller injection is on, so
from such a process `spawn_steer` against a run it cannot prove it owns is refused
with 404 `task_scope_denied` and an error text naming the identity gap and the
`kirocrew doctor` strict-identity diagnosis, and `spawn_list` shows it only
parentless runs. That is the intended fail-closed posture: a run's task text, id
and parent key are what a steer needs, so an identity-less caller is shown none of
another session's. The default install is not that shape: `_resolve_session_key`
reads the gateway-injected caller context, the MAC-signed per-session token, the
`KIROCREW_SESSION_KEY` environment and the PID-file ancestor walk in that order, so
a session's own kiro-cli process carries its key and its run controls are
unaffected.

**An app token is not the owner.** A request that carries an app claim and no
`internal_auth` reaches only a run recorded under its own app: the live run's
`app`, a queued row's `app`, or the persisted record's
(`subagent_persistence._record_app`), whatever session started the run. A queued
run's synthetic terminal record retains its `app` when policy re-entry refuses
it, its wait expires, or it is cancelled before startup. Every
route behind `_spawn_scope_refusal` answers 404 `task_scope_denied` for any
other run, a native card included, and `spawn_list` drops the live rows of other
apps and of the owner as its queued and persisted halves already do.
`spawn`, `spawn_continue`, `lost` and `mark-collected` refuse a nonempty
`parent_session` that is not the app's own (409 `member_identity_unavailable`).
`token_auth_callers.app_owner_of_session_key` resolves that exact key in its
namespace: `cron:<id>` and `cron:<id>:<run>` use only the job's `created_by`;
`subagent:<id>` uses only the run's `app`; `dashboard:<name>` uses the named
slot's `_app` only when it has no `linked_session_key`. Other keys require an
exact slot `linked_session_key` match. A colliding slot name or linked slot
cannot supply ownership of a cron or subagent key. An empty parent stays allowed.
For `lost`, the batch's recorded owner must be the calling app and the supplied
parent. The gate records that owner (`_batch_owner`, `(app, parent session key)`)
wherever it counts a submission, from the app the route handed it, so the record
covers every member whatever its state: running, queued with no run yet, refused,
finished or evicted. Both counting sites check and claim the batch synchronously,
without yielding. A conflicting submission involving an app is refused before
counting and leaves the recorded owner and expected total unchanged. Its refusal
carries no batch id, so it cannot announce task text or failures into that wave.
Owner-only members may span parents; those batches have no single owner.
`finalize_batch` drops the record. The owner's batch, another
app's, a mixed batch and one with no recorded owner answer the same 409 without
changing accounting or announcing a completion; the internal reaper retains its
lost-submission backstop. `mark-collected` checks every supplied run id against
the app and parent before marking any run. Both refusals audit `spawn.batch`.
`spawn` applies the same batch ownership check to an existing `batch_id` before
calling the manager, with audit operation `spawn.create`; an id absent from the
owner record, the run records and submission accounting starts a new batch and
is allowed.
Only a request with an empty app claim and no `internal_auth` is the owner's.

- `running -> list[SubagentInfo]` — currently running agents
- `count -> int` — number of running agents
- `max_concurrent -> int` — the EFFECTIVE capacity limit (`min(user cap, adaptive cap)`)
- `user_max_concurrent -> int` — the user's resolved cap, the ceiling the adaptive bound sits under

## SubagentInfo

```python
@dataclass
class SubagentInfo:
    id: str               # 16-char hex run id (see _RUN_ID_HEX_CHARS)
    task: str             # original task text
    started: float        # time.time() at spawn
    done: bool            # True when finished (success or error); a plain field, and writing True wakes wait_done()
    result: str           # LLM response text (trimmed to completion_keep for the event)
    result_path: str      # ~/.kiro/crew/subagents/<id>/result.txt (full transcript); "" for a non-persistent run, which writes none
    result_truncated: bool  # completion copy dropped content → event carries summary+path
    error: str            # error message if failed
    elapsed: float        # seconds from start to completion (set in _run finally)
    credits: float        # cumulative reported credits across all attempted turns
    tool_count: int       # observed tool calls (incl. auto-approved); drives running-card progress
    tool_calls: list[dict]  # the newest 50 finished calls' card rows (subagent_manager/card_tool_results.py); GET /api/spawn/{id} reads them
    last_activity: float  # time.time() of last stream event; reset to _exec_started; drives idle-stall
    stalled: bool         # reaper flagged this subagent as idle/stalled (UI signal)
    stop_reason: str      # ACP stop_reason of the completion that ended the run
    stop_class: str       # classify_stop_reason() class (succeeded|stalled|recovering|cancelled|failed)
    partial: bool         # result is text streamed before a non-success completion, or before a transient generate failure the run kept, or a completed turn that called a tool and left no reply
    _awaiting_approval: bool  # blocked on a human approval prompt (spawn gate or mid-run tool) → exempt from idle-stall
```

## Session Lifecycle

The run is `RunEventCoordinator` in `subagent_manager/run.py`. It holds the run's
read surface (`get_impl`, `is_queued_impl`, `running_agents_for_impl`, the
queued-depth and pending-work reads), the publication of the queued depth, the
MCP-server notices and the tool-approval ladder (`_permission_policy`, with its
approval prompt and narrator), and binds its other members by name from five sibling
owners: `run_records.py` (the off-loop `state.json`, `result.txt` and
cleanup-identity writes), `run_lifecycle.py` (`_run_impl`, the session teardown, the
reap ending, the activity stamp and the lifecycle events, the turn cap and the
completion keep), `run_turn.py` (`_run_inner_impl`: the session, the prompt and the
streamed turn with its nested `_stream_with_transient_retry`; the pre-stream steps it
calls -- the restore of a continuation's protected memory mode (`restore_memory_mode`),
the inherited approval policy, the shared or dedicated session acquisition,
the cleanup identity, the refusal of a run whose model pin the session withheld
(`refuse_withheld_pin`), the child's memory and folder steering, the spawn records,
the `AgentSpawn`/`UserPromptSubmit` hooks, and on a new session the line
naming a named agent's `model` pin a claude session does not apply, or the KAS start
notice's line that the agent's own file refuses every shell command (also added to the
run's `guard_note`, so its completion and `spawn_status` carry it), prepended to
the prompt and logged as a warning (`session_start_notice`) -- are plain functions in `turn_session.py`,
which read the names tests patch on `kiro_crew.subagent` through a call-time
`sys.modules` lookup, and which is not an owner: every `run_*.py` sibling is one),
`run_yields.py` (the
stop-recovery, dependency, infra-retry and input waits, the lane resume, the
`running` mark, the dependency verdict, and the stop-recovery note and error text)
and `run_start.py` (the session-sharing decision, the dedicated-start price, the
start-queue gate marks, the shared-session create and its late adoption). Each
owner's member is a module-level function taking `self`, bound under its own name
(the two `*_db` members and `_park_cause` through `staticmethod`), so its `__qualname__` is the bare
function name and its `__module__` the owner. The watchdog's stall line names a loop
callback by its `__module__` and `__qualname__`, so the record drain's done-callback
reads `kiro_crew.subagent._hold_for_detached_writer_impl.<locals>._settled`, with no
class prefix. A `*_impl` member still runs on `kiro_crew.subagent`'s globals
(`bind_component_globals`) and any other member on its owner's. `run.py` keeps the
members that read the module globals its callers patch (`_QUEUE_DEPTH_RETRY_SECS`,
`_queue_depth_clock`, `permission_pre_tool_block`) and `_warn_unusable_mcp_servers`,
which logs through `getLogger(__name__)`; `_dependency_report_db` in `run_yields.py`
names that logger, `kiro_crew.subagent_manager.run`, literally. New work for one of
those concerns goes to its owner.

1. `spawn()` increments `_running_count`, creates asyncio task
2. `_spawn_with_approval()` (no auto rung matched): requests approval through `on_spawn_approval`, whose callback sets the wait
3. `_run()` captures the effective deadline on `SubagentInfo.timeout_secs` only while the record still carries the zero sentinel (unexpected-cancel recovery respawns the same record and keeps its nonzero captured deadline), and wraps `_run_inner()` with `asyncio.wait_for(timeout_secs)`
4. `_run_inner()` resolves `parent_policy` (the chain under the tool approval ladder), creates session `subagent:{id}` via `SessionManager.get_or_create(approval_policy=parent_policy)` — policy is persisted on the new session. That dedicated claim, on the dedicated arm and on the shared arm's fallback to a dedicated process, runs the whole ACP start (spawn, `session/new`, the agent's `session/set_mode`). When a control-plane timeout ends it before any prompt, the claim runs once more after `transient_retry_delay(1)`, with a `subagent_retrying` event, unless the run is stopping (`turn_session._claim_with_one_retry`). The re-claim `reproject_claimed_session` makes for a stale session goes through the same wrapper, so the run gets one retry across both claims. The timeout is the one the dashboard chat retries at its claim (`_is_start_request_timeout`): a transient `AcpRequestTimeout` with neither `session_start_failed` (a `session/new` or `session/load` stall, which the adaptive controller counts) nor `mcp_readiness_timeout`; `AcpRuntimeOverloaded` is not transient. The failed claim dispatches a kill of its process before it raises (`_end_started_provider`), and the retry waits before it starts the replacement. A second such timeout ends the run with `start_timeout: the session start timed out again after one retry: …`. The shared arm's own `session/new` timeout keeps its late-start collector and is not retried. A new session (either arm) then holds its first prompt until each MCP server its agent spec declares has reported, at most `UNATTENDED_MCP_WAIT_SECS` (`agent_sdk.mcp_problems.wait_for_declared_mcp`, the wait cron, task and workflow runs take), or `SHARED_RUNTIME_MCP_WAIT_SECS` (120 s) on a shared process, whose one engine starts every co-tenant's servers (32 sub-agents at once on one engine: 36 of 64 runs prompted past 30 s with servers still starting; `mcp_problems.unattended_mcp_wait`): a spawn prompts as soon as its session opens, so the start's 5 s brief wait (`MOUNTED_MCP_WAIT_SECS`) left a slow server, such as a routed one on KAS, out of its first turn. A server the parent's live session holds as failed, or as still starting more than `MCP_SERVER_WAIT_SECS` after that session began (`SessionMcpReport.given_up`), is not waited for (`seen_by=` the parent's provider): it would only run the wait to its bound. One the host is re-attempting is waited for, unless its last failure was a start that ran out of time (`is_start_timeout_failure`), whose second start takes as long as the first. A spawn with no parent (a CLI spawn) waits for every declared server
5. Streams through ACP with context injection, tool approval cascade, and turn counting
6. On completion (in `_run` finally block): spawn a shielded report that fires `subagent_done` with terminal `elapsed` and cumulative `credits`, then calls `on_done`. Session release/reset and concurrency-slot release proceed independently of the report; successful delivery waits for teardown before marking the result delivered and stores both usage values in that delivery tombstone.
7. On timeout (only a run with a positive deadline has one): `error = "Timed out after {N} minutes"`, where N is the run's captured deadline, unless the run already claimed its completed ending (the ending claim below), which the deadline only cuts short. The text the run streamed before the deadline is its result, kept as a limit's is (`limit_bail.keep_streamed_partial`): stripped, redacted whole, flagged `partial` and held to the completion keep, so the parent's completion quotes it under the failed ending; the reaper's deadline reap, a cancel that fails the run (step 9; a user Stop keeps its neutral record) and the overflow and session-not-found give-ups keep a run's streamed text the same way, and a run that streamed nothing but whitespace reads as the error alone
8. On turn limit or credit budget (neither is set by default except the credit budget): `error = "turn_limit:{turn_limit}"` or `"credit_limit:{credits}"`, the cause chosen by `limit_bail.limit_reached` at the run's own tool call. The run answers the request that crossed the limit and records this ending, then awaits the provider's `cancel(wait_ack_timeout=0)` once. When it answers `acked`, the run reads the same stream to its end (`subagent_manager/limit_bail.py`) and bails every permission request on the way with the limit's bail reason, before any count or grant; the run loop dispatches no other event then (a structured-status event still reaches the lane wait inside the stream, as on any prompt). It keeps the first terminal after the cancel, also when a later read fails. When that terminal is not the session handle's `cancel_unacked` and its usage carries billing (`usage_has_billing`), it is settled into the run's credits and written as the prompt's usage row. A cancel that is not `acked`, a read that raises (such as the per-session client's cancel-grace `AcpError`) or ends before the first terminal, `cancel_unacked`, and a terminal with no billing write no row, and the attempt settles from the provider's current prompt stats. The ending is final: whatever the attempt held back, no refusal resume, stop recovery or retry follows, even for an `end_turn` answer. When the provider stream ends, with or without a terminal, Stop hooks fire once for the prompt with that terminal, as for a stopped prompt, and cannot continue it; a cancel that is not `acked`, a read that raises and a cancellation of the run before the stream ends fire none. The run is `done` during the read: a user Stop then is answered as for any finished run (`cancel()` returns False) and the run ends when the read ends, while a deadline or another cancellation of the run task cuts the read and keeps the recorded ending. The read holds the run's tombstone and `subagent_done` until the backend answers the cancel: the transport bounds that read by its cancel grace from the cancel (`_CANCEL_GRACE_SECS`, 10 s) plus its poll or read interval, and the run then also waits for its refusals and the prompt's Stop hooks. The text the run wrote before the limit, less the steering acks, quoted markers and `[OPTIONS:]` tags every ending strips and redacted whole (credentials, exfiltration URLs) before the completion keep cuts it, is its result, flagged `partial` (`result_truncated` as on any ending, `limit_bail.keep_limit_partial`), so the parent's completion quotes it under the failed ending; with no text left, or only whitespace, the result is `_Partial output._` and is not flagged. The child-escalation limit (`error = "child_escalation_limit:{limit}"`, the limit being `limit_bail.child_escalation_limit`: `max(turn_limit * 3, 60)`, never above `CHILD_ESCALATION_CEILING` (3000), and 3000 with no turn limit, so a run's own uncapped tool-call limit does not raise this separate bound) ends the same way
9. On `CancelledError`: by cancellation source (see **Terminal-State Contract** below) — user stop → neutral `user_stopped` record (NO error); shutdown / spent one-shot → `error = "cancelled"`; anything after the run claimed its completed ending (the ending claim below) → completed; any other unexpected cancel → one-shot auto-continue via `_schedule_cancel_recovery`

**Early WS event firing**: `subagent_done` WS event is fired in the `_run` finally block BEFORE the slow `reset()` + `on_done()` path. This ensures the dashboard receives completion status within seconds of the run's end, not 30-90s later when `stream_and_collect` finishes processing. A run that stops at a limit ends after its read (step 8).

Credit accounting is per attempted provider turn, not only per successful run.
It uses the shared provider-billing snapshot, attempt-usage, and `TurnUsage`
accumulation path from `llm_helpers`, preserving every billing dimension while
exposing cumulative credits on `SubagentInfo`. Each `EVENT_COMPLETE` contributes
its event usage, except at a run limit, where only the terminal that step 8 records
contributes;
an attempt that exits through an exception or a cancellation, and a limit's prompt
that records no terminal, read the provider's current prompt stats instead, unless a
limit's prompt already holds its billed terminal. This includes billed
transient retries without double-counting the final completion. A completion
withheld for infrastructure retry or stop recovery settles before re-admission,
so refusal or cancellation during that wait cannot discard its event usage.
Providers that do not bill in credits report `0`; display surfaces omit the credit
label for that value rather than claiming the run was free. The cumulative credit total is
included in live and reconnect `subagent_done` frames, shown in the expanded
terminal card body as the localized “Used … credits” summary, and included in
completion, delivery-failure, and wave-digest messages. The same accounting sums the
run's dollar cost, and `SubagentInfo.cost_usd` keeps that sum when it is finite and
non-negative (else `0`); the live and reconnect `subagent_done` frames carry it as
`cost_usd`, and `subagent_snapshot` does not. Restart-orphan notices
omit usage because a run the restart caught has no settled terminal billing record.
Card headers retain elapsed time only so billing text does not crowd the status
and model chips in a narrow rail. A managed terminal card without positive reported
credits shows the run's dollar cost, formatted as the chat's turn line formats it,
when that cost is positive, and identifies the usage as unreported only when neither
is reported. A card rebuilt from the crew log after a restart shows credits only,
since the crew log records no dollar cost. Backend and dashboard duration formatting
both round to whole seconds before applying the one-minute display boundary. Native harness
subagents omit the usage summary because they share the parent billed turn and
have no independent run record.

The run total is a completion summary, not another billing-ledger entry: it is
never added to account-level usage totals. Successful-turn records and this
summary use the same reported provider usage, but failed-attempt credits can
make the run total larger than the successful-turn records alone.

Successful delivery stores elapsed time and credits in the existing delivery
tombstone; abnormal terminal paths store them in their failure tombstone. No
post-completion `state.json` writer is created, so terminal reporting cannot hold
parent delivery or later resurrect a pruned state file. A crash before delivery
can leave a legacy-shaped record without terminal usage; readers omit missing
fields rather than inventing zeros. The status endpoint `GET /api/spawn/{id}`
reads terminal usage from the live record, and for a run no longer registered
from the tombstone only (`messaging_api/run_views.py`); usage in `state.json` is
never read, and a non-finite or negative tombstone value is omitted. `GET /api/spawn` keeps its existing
fields because no list consumer displays terminal billing.

An attempt settles once at the outer run boundary as well as before a retry or
limit return. This includes cancellation or failure while handling an event
(approval waits, state writes, and chunk delivery), not only inside the provider
stream. An unchanged prompt-stats holder is not charged again when an attempt
fails before starting a new prompt. The active accounting record is shared with
terminal reporting: the reaper settles it before recording a tombstone or
capturing a completion payload, even when the cancelled consumer is still
draining a state writer. The consumer's eventual cleanup cannot count that
attempt again.

## Terminal-State Contract (stopped vs failed vs completed)

A record's terminal outcome is three-way, with a **single canonical source**: the `SubagentInfo.outcome` property (`"stopped" | "failed" | "completed"`). Every `subagent_done` emission (live, `_run` finally, `_force_reap`, WS reconnect replay managed + native), `native_subagent_snapshots`, the `/api/spawn` listing, and tombstones carry `outcome` explicitly. Consumers MUST use `outcome` — never re-derive from `error`-nullability (the legacy `error ? failed : completed` idiom misreports a stopped agent as completed). `stopped`/`error` remain on the wire for compatibility:

| Outcome | Record shape | UI/consumer meaning |
|---|---|---|
| `stopped` | `user_stopped=True`, `error` **unset** | neutral: user killed it; partial result preserved; NOT a success, NOT a failure |
| `stopped` (`start_rejected=True`) | the row above, set by `subagent_ending.mark_start_rejected` | a person rejected the start card: it never ran, and the parent is told not to start it or another for the same work unless the person asks |
| `failed` | `error` set | failure (tombstoned, counted in Stats) |
| `completed` | neither | success |

`outcome` is the coarse fold of `SubagentInfo.ending`, a `SubagentEnding` (`subagent_ending.py`) decided by `classify_ending` in one fixed order: `user_stopped` gives `interrupted_by_parent` (`stopped`); an `error` gives `reaped` when a deadline or the reaper wrote it (`_deadline_ending`, set by the run's own `wait_for` timeout, `_force_reap`'s synthesis and `_record_reap_ending`) and `failed` otherwise, including a run that recorded its own error before a reap tore it down (both `failed`); `partial` without an error gives `partial` (`completed`); anything else is `completed`. The parent's completion announce (`_compose_subagent_completion`) takes its status from the ending, so a reaped run reads `reaped` rather than `failed`, with the error text naming the deadline or limit, and the wave digest marks a completed member partial from it. Nothing else carries the ending: the `subagent_done` frame, tombstones and replays carry `outcome`. The terminal report makes the ending final through `TerminalCoordinator._finish` in one order, settle then record then flip: pending credits are settled, the crew log closer and the terminal metric are written, `done` is set and the report hold armed, and only then is `subagent_done` broadcast.

- A user stop is neutral **in the record itself**: `cancel()` sets `user_stopped=True` and neither it nor `_force_reap` ever synthesizes an `error` for it, except the `kill failed: …` text a stop that could not end the process records.
- **A completed ending is a claim, taken first or not at all.** A run whose stream delivered a whole answer takes `SubagentInfo._ending_claimed` synchronously, before any await, unless a stop already did (`done`, `_reap_started`, `user_stopped`, or an `error` a failed child under `on_child_failure=fail_parent` or an expired wait stamped while its cancel is still scheduled); every stop path then treats the claim as `done` — a Stop returns False (with no stagger-queue lookup, since a registered run is never queued), a parent end and a reap stamp nothing, and neither a failed child under `on_child_failure=fail_parent` nor an expired wait stamps an `error` on it — so a stop landing while the claimed run writes its result cannot leave the run returning with no ending recorded (see the ending claim under Unexpected-Cancel Recovery).
- **A reap's echo is recorded as the reap, never as a runtime death.** `_force_reap` tears a dedicated run's session down (`sessions.reset` → `provider.shutdown()` → `runtime.kill(reason="provider shutdown")`) BEFORE it cancels the run task, so the in-flight `client.stream` observes the kill first and raises `AcpProcessDied` — `Runtime process died during prompt — killed (provider shutdown) [returncode=<not reaped>]` — inside `_run`'s `except Exception` arm, ahead of the reaper's own record. That arm reads `_reap_started` together with `agent_sdk.drivers.acp_vocab.is_runtime_death(exc)` (the `AcpProcessDied` test, offered from the driver vocabulary so application code never names the ACP class): both true, the exception is the ECHO of our own teardown; any other exception under a reap is the run's own fault and keeps the existing failure path and traceback and the record names the stop — `_stop_origin` ("stopped by user", "parent conversation ended (<verb>)", "reaped after Ns (<reason>)", written by `cancel()` / `cancel_for_teardown` / `_force_reap` next to the `_reap_started` marker) and the reap's own tombstone cause `_reap_reason` (`user_stop` / `parent_end` / `reaped` / `startup_timeout`; the parent-end teardown writes it before calling `cancel`, a bare `cancel` is the user's Stop, and `_force_reap` fills in its own reason only when none is set — nothing is inferred from the origin text, and every writer assigns only when the field is still empty, so the FIRST stopper keeps the attribution when a user Stop and a parent end race). `tombstone_terminal_state` maps `parent_end` to the task queue's CANCELLED like `user_stop`, so boot reconciliation settles such a row instead of recovering a deliberately ended run. No path writes `stage_cancel`; a tombstone that carries it maps to CANCELLED (`subagent_manager/admission/types.py`). Neutrality is decided by the FIRST stopper, `SubagentInfo.stop_is_neutral` (`_reap_reason in _NEUTRAL_REAP_REASONS` = `user_stop` / `parent_end`), never by `user_stopped` alone: a Stop that lands while a deadline reap is already tearing the run down sets `user_stopped` too, and both the echo arm and `_force_reap`'s own record put the flag back so the late Stop cannot convert a claimed deadline failure into a neutral stop. A user stop and a parent end stay neutral (`error` unset, `outcome == "stopped"`, partial output preserved); a deadline reap is a failure whose `error` names the deadline. The gateway log gets ONE line — INFO for a user's own stop, WARNING for a parent end or a deadline reap — never `Subagent X failed` at ERROR with a traceback. Recording the death text as the run's error, tombstoned `cause="error"`, sends every reader of a run "dying at random" (a user Stop-all, an identity-sweep parent end) to the provider, the OOM killer and the leak reaper in turn. `_reap_started` (not `reaped`) is the gate because the reaper sets `reaped` late, after the awaits; the record is still first-arrival (`if not info.done`) so the reaper's own synthesis is never duplicated. Pinned by `test_subagent_reap_attribution.py`. A session-sharing run's reap kills no runtime: its provider shutdown cancels the run's turn on the shared process, so the stream ends with `stop_reason=cancelled` (or `error: cancel unacked` when a stalled runtime never answers the cancel) rather than raising. That ending, under a reap in flight that is not a user Stop or a parent end (`stop_is_neutral`) and outside a shutdown's drain (whose `close_all` may have sent the cancel), is the same echo (`run_yields._shared_reap_echo`): `_run_inner`'s tail writes no error and records nothing, and `_run` records the reap's ending (`_record_reap_ending`) and leaves the report to the reap, so the parent reads `reaped` with the deadline named, never `turn cancelled by the runtime` (`test_subagent_shared_reap_cancel_echo.py`).
- Every emission carries the flag explicitly: live `subagent_done` events, the `_run` finally emit, `_force_reap`'s emit, WS **reconnect replay** (managed and native), `native_subagent_snapshots`, and the `/api/spawn` listing all include `stopped`. Cancelling a native card persists `stopped` on the slot tracker record so replay reconstructs it as stopped.
- The gateway completion consumer (`_subagent_done`) classifies three-way: a stopped agent is announced ⏹ with the record's own `_stop_origin` as its status ("stopped by user" when a user pressed Stop; a parent-end verb otherwise, so the announce never credits the user with a stop they did not press), and partial output flagged. A stop that fell short (its kill failed or never decided) keeps that text in `error`, and the announce adds it as an `Error: <reason>` line after the stop sentence, so the parent reads the same failure `spawn_status` shows as `[ENDED WITH ERROR · <reason>]` (`test_subagent_stop_kill_failure_reported.py`).
- **Intentional-cancel rule**: every code path that cancels a subagent task on purpose MUST set a terminal marker first — `cancel()` → `user_stopped`, `cancel_all()` → `_shutting_down`, `_force_reap` → `reaped`. An unmarked cancel is treated as unexpected and recovered once (below). Enforced MECHANICALLY, not by convention: all in-module intentional cancels route through the `_cancel_task_intentionally(task, info, reason=...)` chokepoint, which verifies a marker is visible before cancelling (a missing marker logs an error and consumes the recovery budget defensively so a mis-marked cancel can never zombie-respawn), and a source-scan test asserts no raw `.cancel()` on a managed run task exists outside the chokepoint.

## Stop reason → state (`classify_stop_reason`)

`EVENT_COMPLETE` only says the stream ENDED. The ACP layer sets `stop_reason` on it (`acp/types.py`: `end_turn`, `cancelled`, `stale_recover`, `refusal`, `max_turn_requests`, `max_tokens`, `error: tool stall`, `error: compaction failed`, `error: …`), and every completion consumer — the main chat (`_on_complete` in `dashboard/chat_turn/turn_stats.py`), the sub-agent run (`subagent_manager/run_turn.py` and `run_yields.py`), nested children (same path), the task runner (`task_executor.py`), an agent cron run (`_cron_stopped_early` in `slack/gateway_runtime/cron_verdict.py`) and a webhook turn (`_run_hook_inner` in `dashboard/handlers/hooks.py`: every class but `succeeded` and `cancelled` is outcome `error`) — maps it through ONE function, `acp.types.classify_stop_reason(stop_reason, *, compaction_transient=False) -> StopClass`. No entry spells its own `startswith("error:")` or a private retry budget; `test_subagent_stop_reason_consistency.py` pins both the table and each entry's use of it; `test_cron_turn_request_cap.py` pins the cron column.

| `stop_reason` | `StopClass.name` | recoverable | Sub-agent run | Main chat | Task runner | Cron run |
|---|---|---|---|---|---|---|
| `end_turn`, absent | `succeeded` | — | `outcome=completed`, `record_success`, taskq `done` | normal completion | step `PASSED` | `ok`, `record_success` (a clean gate tally, after the delivery returns) |
| `error: tool stall` | `stalled` | yes | continue-nudge in place ×`STOP_RECOVERY_MAX_RETRIES`, then `failed` (partial flagged) | `slot._tool_stall_retries` continue-nudge ×`STOP_RECOVERY_MAX_RETRIES`, then "Session stuck"; skipped while a Stop is pressed or was pressed during the turn | attempt fails → existing bounded retry ladder (retry prompt names the stall) | same as `max_turn_requests`: a cron turn has no continue-nudge of its own, so `_cron_stopped_early` records "a tool call hung and the tool-stall watchdog ended it" with the stop reason in `last_error` and the alert |
| `stale_recover` | `recovering` | yes | same budget as `stalled` (the sub-agent has no reset+resume ladder; a truly wedged session stalls again and exhausts the budget); a run that streamed nothing yet (no text, tool call or native sub-agent activity) re-sends the prompt that was probed instead of the nudge | session reset + resume + continue-nudge, `slot._stale_recovery_retries`; the nudge is the tool-stall one when the terminal names a stalled call; a turn that streamed nothing, not even native sub-agent activity, re-sends the message verbatim; the continue-nudge, like the verbatim re-send, is not queued while a Stop is pressed or was pressed during the turn | attempt fails → retry ladder | the stream raises (`unfinished_turn_error`): the failed-run path |
| `cancelled` | `cancelled` | no | `user_stopped` → neutral `stopped` (error unset) with the run's own `user_stop` tombstone, since the stop's reap writes none for a run already done and the next start would announce it as lost to the restart (a process that outlives the reap's kill is then flagged `leaked_process` on it); otherwise `error="cancelled (stop_reason=cancelled)…"`, tombstone `cancelled` | user stop | attempt fails → retry ladder | a Schedule-page cancel files `cancelled`; otherwise the gate verdict decides |
| `error: compaction failed` | `failed`; `recovering` only with `compaction_transient=True` | only transient | terminal `failed` (verdict not passed: no in-place replay is safe) | passes the ACP verdict; transient + no model text or tool call yet (a control notice such as claude's "Compacting..." does not count) → re-queue; otherwise, unless the person stopped the turn, a terminal `compaction_failed_turn_ended` row says the turn ended and a message continues it | attempt fails | same as `max_turn_requests` (no transient verdict is passed) |
| `refusal` | `failed` (`retryable=False`) | no | `failed` | actionable refusal notice, no retry | attempt fails | same as `max_turn_requests` |
| `max_turn_requests`, `max_tokens` | `failed` (`retryable=False`) | no | `failed` | `max_turn_requests`: the step-limit card (`turn_step_limit`, an error row offering Continue), no retry and no empty-turn continue; a channel turn ends on the same sentence | attempt fails | `error` and one alert, text kept behind the reason; one `record_failure` for a clean tally, else the gate verdict's own count and exemptions; a sequence step is the run's last |
| other `error:*` | `failed` (`retryable=True`) | no | `failed` | pipe-death re-queue (`_acp_pipe_death_retries`), skipped while a Stop is pressed or was pressed during the turn (so `error: cancel unacked` never re-runs the stopped turn) | attempt fails | same as `max_turn_requests`, not re-run; not read as a failure when a cancel or the reaper already took the run (`error: cancel unacked`) |
| anything else | `failed` (`known=False`) | no | `failed`, error names the unexpected reason | logged as unexpected, handled as `failed` | attempt fails | same as `max_turn_requests` |

`StopClass.kept` is True for `succeeded` and for `max_turn_requests` / `max_tokens`: the backend kept the turn in its transcript. Only the post-compaction re-arm reads it (`messaging/turn_bracket.reinjection_landed`); every column above keeps the class.

`STOP_RECOVERY_MAX_RETRIES` (3) is the one continue-nudge budget shared by the main chat and the sub-agent run. It is a re-export of `recovery.ladder.SESSION_RECOVERY_MAX_ATTEMPTS`, the ladder's L3 in-place budget, which the main chat's pipe-death re-queue (`slot._acp_pipe_death_retries`) reads as well — one number for every "continue this session on the same runtime" count (`test_runloop_integration.py` pins the identity).

**Sub-agent in-place recovery** (`_stream_with_transient_retry` → `_yield_for_stop_recovery`): a `recoverable` completion is WITHHELD from the run loop while budget remains and no terminal marker (`user_stopped`, `_reap_started`, `reaped`, `_shutting_down`) is set. The run then

1. **yields its LANE slot through admission** — `admission.yield_slot(info, WaitRecord.dependency("session:<stop class>", source=liveness_oracle))`: `_release_slot` + `_running_count -= 1` + `_drain_queue()`, so queued work starts; the session (process, FDs, memory) stays alive and keeps its residency charge (SPEC-ADDENDUM §2: the logical slot is released, real resources are not pretended away). If a typed `waiting_input` status already yielded the slot earlier in the stream (below), this step is skipped;
2. the durable row goes **`running -> waiting_dependency` under the run's own lease** (`wait_json` names the scope and the oracle as evidence) and a `stop_recovery` task event + progress marker (`{phase: yielded|readmitted, stop_class, attempt, slot_released}`) is appended. It deliberately does NOT transition to taskq `recovering`: that is the LOST-OWNER state, drops the lease and makes the id claimable — i.e. a duplicate run of the same task while the owner is alive;
3. emits `subagent_waiting {state, reason, resume, residency_charged}` (from `yield_slot`), `subagent_recovering {attempt, max, stop_reason, stop_class}` and a SEL `subagent.stop_recovery` record;
4. **re-admits through the pump** (`_await_lane_resume`: `admission.request_resume` queues a `_resume_id` entry at the front of the window; the coroutine parks on `info._resume_event` until `resume_grant` sets it — slot held again, row `running` under a NEW generation, `subagent_resumed`; bounded by `_RECOVERY_SLOT_WAIT_SECS`; never a poll of the running count) and sends `TOOL_STALL_RECOVERY_PREFIX` + `build_tool_stall_recovery_prompt(...)` on the SAME session — the preserved partial is finished, the original task is never re-sent. The one exception is a `stale_recover` completion of a run that has streamed nothing (no text, no tool call: the transient branch's `_had_activity` test; and no native sub-agent activity of this session): the probed prompt may not be held by the agent at all, so the prompt that was probed goes out again: the run's original prompt through `_active_line`, as the other replays of it do, or a Stop-hook continuation as it was written. `stuck_input` is read from the completion's typed `status.wait_reason == waiting_input` first, the evidence-text marker second; `processes_terminated` is parsed from the terminal evidence so the continuation knows which old shell processes the watchdog ended and still checks for survivors. If re-admission is refused (deadline, shutdown, stop, reap) the resume entry is withdrawn, the budget is spent and the withheld completion is surfaced as `failed`.

**Typed input wait (W4)**: an `EVENT_STRUCTURED_STATUS` frame whose `status.wait_reason` is `waiting_input` (execution layer or liveness oracle; `acp-client.md` § Structured status protocol) makes the run yield its lane slot at once — `WaitRecord.input(tool_call_id)`, row `waiting_input`, `subagent_waiting {state: waiting_input, resume: input}` — while the blocked process stays resident. Under the default `cancel` policy the `error: tool stall` completion that follows re-enters through step 4 above.

**L1 — a tool call the gateway refused** (`_yield_for_infra_retry`): a completion that ended NORMALLY (`end_turn`) while the session handle's `last_infra_error` is an `InfraError` (the MCP stub's `-32001 capacity`, spawn-queue timeout) is withheld the same way. `default_ladder().observe_failure(L1_tool_call, unit="subagent:<id>", retry_after_secs=…)` decides retry-or-escalate and gives the jittered delay; on `retry` the delay becomes the `retry_at` of a `DependencySignal` on scope `mcp_gateway:<class>` and the run parks on the coordinator (below) so every sub-agent refused by the same gateway waits on ONE schedule and wakes by capacity; the continuation is `build_infra_retry_prompt` (re-issue exactly the refused call) on the same session. Once the ladder escalates, the completion is surfaced as the normal completion it was — the parent sees the refused call in the result. This is in-place, not a `retry_wait` re-dispatch: a registered run re-dispatched under its own id would double-report.

**Usage rows of a continued prompt**: a withheld completion (in-place recovery or L1) is settled into the run's credits and written as its own usage row before its Stop hooks fire and the run waits for re-admission, and a turn resumed after a host refusal is settled and written as its own row after its Stop hooks fire, before the resume prompt is sent, so the Usage page counts the prompts a stall recovery, a capacity refusal, a host refusal or a held-back completion continued or ended. A withheld completion that surfaces keeps that one row: the run's ending does not write it again (`test_subagent_continued_prompt_usage_rows.py`).

**Durable row timing**: the row is `starting` from claim through session creation, the session-start gate and any late adoption; it becomes `running` at the run's FIRST stream event addressed to its own session (`ensure_running_marked`, `SubagentInfo._taskq_running_marked`; a `runtime_global` co-tenant broadcast does not count) — or, for a provider error / stall that lands before any frame, at the moment the wait is recorded (the turn WAS issued on a live session, and a wait can only be written on a `running` row; a `starting` row would be parked `retry_wait` instead). A late adoption writes `running` at adoption (it leaves the claimable `recovering`).

The MECHANISM that delivers that invariant is the write channel, not luck. `ensure_running_marked` POSTS the mark and `yield_slot` POSTS the wait write, so on the store's single writer thread the wait lands behind the mark even when both are issued in ONE synchronous block — which is the normal case, because `session_handle` yields every event of one update back to back and appends the structured status to that same list. The dependency path is the exception and does not come through `ensure_running_marked` at all: `coordinator.report`'s wait write chooses wait-vs-park from its own result in the same critical section, so `_dependency_verdict` hands `(coordinator, store, task_id, signal, generation)` into `_dependency_report_db` and the mark plus `report` run as ONE unit on the writer thread. The mark it hands over is UNCONDITIONAL — `TaskStore.advance` is what decides, never the in-memory `info._taskq_running_marked`, which is published ahead of a posted write whose refusal reaches nobody, so a flag-gated park would write `retry_wait` on a live resident run. Details and the refused-edge consequences: [taskq.md](taskq.md) § Off the event loop.

**Record**: `SubagentInfo.stop_reason`, `stop_class` and `partial` (True when text streamed before a non-success completion, or before a transient generate failure the run kept — see Transient Retry; also True when a turn that ended normally called a tool, per `made_no_tool_calls`, and left no reply once `[OPTIONS: ...]` is stripped) are set on the completion that ended the run and carried on `subagent_done`; the gateway's parent injection appends the partial under an explicit "did NOT finish" banner when `partial` is set on a failed run. On the kept-success path (`outcome == "completed"`, `partial` set, `error` unset) that banner does not fire: the marker is the warning line that leads a kept generate failure, or the `EMPTY_TURN_NOTICE_AFTER_WORK` sentence (`messaging/empty_turn_copy.py`) that ends a turn with no reply after work. That notice is appended after the keep cap and rewritten into `result.txt`, so it tells the parent to continue rather than resend. The batch digest names the cause: `✅ (partial: ended without a closing reply after tool calls)` for a result ending in the notice, `✅ (partial: backend failed to generate the final response)` otherwise. The wave's final digest keeps such a member under `completed` in its tally sentence and says how many ended without a final reply in the sentence after it; its card meta counts them in `partial`, outside `ok`, and a lone run's meta carries `partial: true`, so the completion card shows them as "No final reply", not as succeeded. `outcome` stays the three-way canonical source (`stopped` / `failed` / `completed`); the class says WHY.

**Task runner**: `task_executor.execute_single_task` raises `_TurnNotCompleted(stop_class, stop_reason, partial=…)` inside the attempt's `try` for any non-success class, so the existing ladder (`MAX_RETRIES`, same-error loop detection, session reset between attempts) owns the recovery and `task.result` keeps the partial.

## Transient Retry (mid-stream 5xx) and dependency waits

`_run_inner` streams through `_stream_with_transient_retry`. A transient backend error (the `-32603` class, per `acp_error_is_transient`) is first shown to the dependency adapters (`taskq.dependency.classify_exception`, [taskq.md](taskq.md) § Dependency waits). When the manager has a durable store and an adapter recognises the error — a provider throttle (`rate_limited`, `concurrency_exceeded`), a 5xx / connection loss (`dependency_unavailable`) — the run does NOT retry in the turn: `_yield_for_dependency` calls `coordinator.report(id, signal, generation)` (ONE store write: `running -> waiting_dependency` with the scope's `retry_at`), releases its lane slot through `admission.yield_slot(persist=False)`, reports a typed throttle to `AdaptiveController.record_provider_throttle(scope)`, arms the pump and parks on `_await_lane_resume(request=False)`. The park's WARNING line ends with its kind as a fixed phrase (`_park_cause`), for example `the dependency is throttling requests` for `rate_limited`, which keeps the "is throttling requests" wording that Kiro Crew's own throttle messages share, so a filter on that wording also finds `rate_limited` parks. The suffix never copies the signal's source or detail, which is an adapter's excerpt of a provider's, a server's or a failed tool's text: in the line it could carry task text from a run that keeps no row, a credential fragment that the adapter's cut split, or a stall signature that the session-health log scan reads. `kirocrew.subagent.dependency_waits` counts each wait the coordinator accepted, in `_dependency_report_db`, by kind and scope family ([metrics.md](metrics.md)). The coordinator wakes the scope by capacity — one probe, then `wake_per_tick` per `wake_spacing_secs` — and a live run's wake comes back through admission (`monitoring.taskq_wake_through` → `request_resume`; admission's `resume_grant` writes the `wake_wait` under the run's generation, so one wake is one write). A successful dependency wake clears any stall and restarts idle time when the run holds its lane slot again. After the grant the run replays the original prompt (zero activity) or sends `_TRANSIENT_CONTINUE_MSG` (any activity, one-shot, same rule as below). Every replay of the original prompt after a failure (after this wake, on a fallback candidate, and in the same-model retry below) first calls the provider's `discard_unanswered_prompt` through `llm_helpers._discard_failed_prompt`, fail-soft and after the wait, as `stream_and_collect` and the dashboard's retry do: on KAS a prompt that failed before any output keeps its user row, so without the rewind the sub-agent would read its task once per attempt. It sends nothing off KAS or for an answered prompt, and a `_TRANSIENT_CONTINUE_MSG` is sent without it. A scope the coordinator fails (attempts cap, wall-clock deadline) releases the parked run through `on_fail` (`SubagentInfo._wait_failed`) and the run ends `failed` with the provider error; a terminal signal (`auth_failed`, `permanent_param_error`, quota with no reset) propagates at once. Two runs throttled by the same provider therefore share one schedule and never two timers; the main chat reads the same schedule (`chat_runner._shared_dependency_delay`) without joining it.

A run parked on any `_await_lane_resume` wait (this dependency wait, the infra retry, the stop recovery) whose own runtime handle is an `AcpSessionProvider` (its parent's shared runtime, or its own on an `ACP_BACKENDS_ACP_RUNTIME` backend) that reads dead is released by the next reaper sweep (`_release_dead_runtime_waits`, within `_REAPER_INTERVAL`, 60 s) and ends `failed` with the error that provider's `ensure_ready()` raises for a dead runtime (`AcpAuthRequired` when it died signed out, else `AcpProcessDied`), the same translation a turn on that provider gets, instead of at its wake or timeout: nothing restarts that runtime under the run. The mark (`SubagentInfo._runtime_gone`) is the (resume event, handle) pair the sweep set, so only the wait it interrupted honours it. A direct `AcpClient` run is left to its wake, which respawns its process, and a run with a prompt in flight to its stream.

The in-turn ladder below handles what no adapter classifies (and every transient when the durable queue is off — `agent.task_queue_enabled=false` — or when the run has no task row and the error is not a provider throttle. The park reports a provider throttle (`rate_limited`, `concurrency_exceeded`, outside `mcp_gateway:*`) with `hold_rowless`, so for a run whose memory mode keeps none (incognito, temporary) `coordinator.report`, which re-reads the row after both wait writes are refused, holds it on the scope's schedule in memory and it waits like a persistent run. Any other `no_row` (another dependency kind, the L1 rung's gateway scope, a coordinator without a `wake_through` seam) makes `_yield_for_dependency` return None, so the error is handled as with no coordinator. A row held by a newer owner or already ended, or a store that cannot say, answers `unpersisted`, which, like a give-up, returns False and fails the run): errors are retried with exponential backoff on the same live session; each retry fires a `subagent_retrying` WS event (chip shows `⟳ retrying`) and a SEL audit record. **Replay-safety**: if ANY activity was observed (text chunk, approved tool turn, or auto-allowed tool call), the retry sends `_TRANSIENT_CONTINUE_MSG` instead of the original prompt — a mutating tool may have executed before the first text chunk, and replaying the full prompt would re-run it. **Budget**: `TRANSIENT_RETRIES` applies only while ZERO activity was observed (replaying the bare prompt is side-effect-free); after any activity, recovery is ONE-SHOT per model — exactly one continuation turn on each, matching the main path's `_posttoken_retry_used` rule, since each post-activity continuation is an independent opportunity to repeat a side effect. When that continue also fails with a capacity or throttle error (`llm_helpers.advance_fallback_after_activity`), the live session moves to the next `agent.fallback_model` candidate, whose own continue takes the in-turn retry with its event and audit record, never the dependency coordinator (the error's scope is the primary's, which the session has just left); any other error, or a spent or empty chain, propagates. The exception is a continue that a throttle or capacity error (`acp_error_is_throttle`, Kiro's per-user rate limit included, or `AcpError.model_unavailable`) refused before its stream sent any event of this session (counted ahead of `drop_echo`, which can hold a chunk and lose it on the error). When no candidate takes the error and no `agent.fallback_model` candidate was applied in this run, the run parks on the error's scope through the coordinator and sends the same `_TRANSIENT_CONTINUE_MSG` again after the wake instead of ending, at most `TRANSIENT_RETRIES` times; the count lives in `_stream_with_transient_retry`, as the one-shot allowance does. The dashboard also sends such a continue again: there each continue is a turn of its own, and one refused before its first token takes the zero-activity ladder ([model-fallback.md](model-fallback.md)). This path is a deliberate divergence from that ladder: only a throttle or capacity error qualifies, a fallback candidate that takes the error goes first, a run that applied a candidate keeps the one-shot rule, any event of this session counts (not only output), and the wait is a park on the scope, not the dashboard's in-turn delay and history rewind. Only those errors qualify: they say the provider declined the request, while a 5xx or a dropped connection does not say the request went unprocessed, so those keep the one-shot rule. The evidence is the one this ladder's zero-activity replay of the original prompt rests on, the events the stream delivered, so it shares that replay's blind spots: a frame that a concurrent command call holds back (`_wait_for_response`), and one that arrives after the dedicated client's stale cut-off. A continue that streamed first and then meets such an error, under the same conditions, starts a new episode: the run parks on the scope the same way and sends `_TRANSIENT_CONTINUE_MSG` after the wake, at most `TRANSIENT_RETRIES` times in the run, counted apart from the refused continue's re-sends. The one-shot rule mirrors the dashboard's per-turn allowance, which each user message renews; a sub-agent's whole run is one turn, so its allowance never renews, and under Kiro's per-user rate limit, which every model shares, no fallback takes the error. A throttle or capacity error refuses the model request, so that request started no tool, and each extra continue follows real progress and carries the same instruction not to repeat finished work. After a continue that streamed, a 5xx, a dropped connection and an unclassified transient keep the one-shot rule. When the coordinator cannot hold the run or a count is spent, the error propagates. Wherever the post-activity continue rule ends the run, a WARNING names the rule and both counts, since the run's error carries only the provider's text. A scope that gives up on the wait ends the run with its own WARNING (`dependency <scope> <outcome>`), not this one. The two ladders (this one and the dashboard's: the `except AcpError` chain in `dashboard/chat_runner.py` and its arms in `dashboard/chat_turn/acp_recovery.py`) are intentionally-identical copies cross-referenced in both sources; a change to either's predicate or budget must be mirrored. Non-transient errors and exhausted budgets propagate to the generic error arm, with one more deliberate divergence besides the continues above: the sub-agent ladder has a terminal keep-output branch that `chat_runner`'s ladder does not. When the one post-activity continue is spent, the streamed output is non-empty and the transient error says "failed to generate a response", the stream ends and the run is kept: the warning "_Warning: the backend failed to generate a final response; this is the output streamed before that._" is added to the delivered result after the `completion_keep` cap and to `result.txt` unless another path already owns the run's ending (`limit_bail.ending_owned`: a Stop, a parent end, a reap in flight or a stamped error, whose ending carries no such note), `partial` is set, and `result_complete` stays false (no complete event). The kept run still counts as a success for `record_success` and `inc_subagent_completed`; that is intended, because the parent got the output. The sibling "failed to process the request" is scoped out and still fails. The interactive chat has its own recovery for this error, so it does not mirror the branch.

## First-Turn Context Overflow Recovery

An `AcpError` carrying `context_overflow=True` is deterministic on the native
session that raised it. A subagent may recover once only when the failure came
from its first attempt on a session-shared runtime (`_session_sharing`), before
any text, tool call, or completed turn, and the run has no `conversation_key`.
A continuation carries the established conversation's identity and history in a
non-empty `conversation_key`; rebuilding it cannot satisfy the
fresh-first-attempt premise, so even a zero-activity overflow is terminal
without consuming the one-shot recovery. A first attempt that already ran on a
dedicated process is terminal the same way, without scheduling recovery or
consuming the one-shot: no transition is evidenced that would be expected to
make a replacement's envelope small enough or different enough to fit, so
another teardown, capacity-wait and spawn cycle is not justified.
The proven invariant is narrower than any diagnosis: a replay on the same native
session cannot shrink the envelope that session was already rejected on, while
one fresh dedicated retry of a shared first attempt rebuilds session and
projection state from scratch. Why the first envelope was too large is not
established here, so this is best-effort recovery, not a diagnosis of the cause.
`_run` marks the run recovering, lets its own teardown
finish (the shared handle is shut), then
reuses the fresh-task recovery scheduler with `_force_dedicated=True`. After
teardown, the scheduler reads the fresh run's recorded `_session_id` and removes
that exact resumable SID through
`SessionManager.forget_conversation_if_sid`. The live `SessionMap` compares and
removes the entry in one `_MAP_LOCK` critical section, so a worker-thread writer
cannot place a successor between the check and deletion. An actual deletion is
then made durable with `await SessionManager.aflush()` before the scheduler
clears startup or process state, waits for capacity, allocates the replacement,
or emits recovery. This is the session registry's persist-before-publish point:
a process exit after recovery can no longer restore the rejected SID from the
last on-disk map. An absent mapping changes nothing and skips the flush; a
different mapped SID is left untouched, skips the flush, and recovery fails
closed. If the flush raises, the scheduler takes its existing terminal
recovery-failure path without allocating or reporting recovery, and the finalize
claim still reports that failure exactly once. A MISSING `_session_id` fails
closed the same way, before any capacity wait or replacement allocation and
without reading, altering, or flushing any `SessionMap` entry:
the identity capture after session acquisition is best-effort while the
allocation may already have persisted a resumable mapping, and with no rejected
SID to compare, a mapped SID cannot be proven to be the rejected attempt rather
than a successor, so a replacement could `session/load` state the run does not
own. Both closed outcomes take the scheduler's terminal recovery-failure arm
(`info.error` names the dedicated-session recovery that could not start) and
report exactly once through the finalize claim.
A `keep=True` run never reaches this recovery: `_sharing_plan_impl` starts a
kept run on a dedicated process, so its first-turn overflow is terminal under the
shared-first-attempt gate above.
The scheduler next clears the first attempt's startup clock
(`_startup_deadline_stamp`, then `_exec_started`), then the retired
runtime's `_pid`, then `_session_sharing` and `_shared_provider`, with every
update before any capacity-wait suspension. The clock goes first because the
startup watchdog (`_is_startup_stalled`) reaps a run with `_exec_started` set,
no PID, no first stream and no turn once that clock passes the startup deadline:
with the PID cleared and the first attempt's clock left in place, a capacity wait
longer than the deadline would be force-reaped as a stalled start. A cleared
clock reads as a run that has not entered `_run_inner`, which the replacement
has not; `_run_inner_impl` re-stamps it as its first statement. The PID-first
order among the identity fields makes concurrent samplers stop
before they can interpret the cleared sharing state; the cleared PID is the
retired attempt's whether it named a shared runtime or the run's own ended
process, and the replacement records its own. The
replacement process therefore starts inside the startup watchdog and receives
fresh RSS sampling instead of inheriting the first attempt's identity. It then
rebuilds native skill projection and MCP Tool Search state rather than replaying
on the session that overflowed. The `_pid` clear is an ordinary
counted site in `test_pid_reader_ratchet.py`, not an owner-marked one: the
marker is reserved for the module that owns a runtime and the function that
ends a process, and retiring a stale reading is neither.

The retry is one-shot (`_context_overflow_retry_used`). A second overflow,
which can only come from the forced-dedicated replacement, or any overflow after
observed activity is terminal. Partial text is preserved as the result, and the
error names the reason replay was withheld, using the same side-effect reading
as the unexpected-cancel gate below: when a tool ran (`tool_count > 0`) the
error says replay could repeat side effects, because the fresh runtime has no
ledger of what the tool changed; when only text, a result or a completed turn
was observed, no state changed, so the error says the produced work was
preserved and replay was withheld to avoid duplicating it, without claiming a
side effect. Replay stays withheld in both cases; only the stated reason differs.

## Unexpected-Cancel Recovery (one-shot auto-continue)

An unmarked `CancelledError` (see intentional-cancel rule) triggers `_schedule_cancel_recovery`: exists for cancellations arriving from outside the manager's lifecycle (parent task-tree teardown around a live subagent), mirroring the main path's cancel recovery. Mechanics:

- **Side-effect gate**: recovery fires ONLY when `tool_count == 0`. The respawn runs on a fresh session with no ledger of prior tool calls, so once any tool has executed the model cannot verify which side effects already happened — the run is finalized instead (error `"cancelled (auto-continue suppressed: tools already executed …)"`, partial output preserved and delivered). Text-only activity is safe to resume.
- One-shot: gated by `info._cancel_retry_used`; the recovered run's own cancel is terminal.
- **Ending claim**: a whole answer — a successful complete event, post-processed into `result` with no await since — takes `info._ending_claimed` synchronously unless a stop got there first (`done`, `_reap_started`, `user_stopped`, a stamped `error`), and records the success stats there. From the claim on, the run ends completed whatever lands: `cancel()`, `cancel_for_teardown` and `_force_reap` (the reaper's too) treat the claim as `done` and stamp nothing, and a cancel, the shutdown or the deadline only cut the tail short — the result write is drained, `done` is set in its `finally`, and every arm of `_run_impl` treats an already-set `done` as first-arrival-wins, its log line saying the run completed. A respawn would re-run finished work, and a failure would discard a whole answer. Because nothing else can end it, the claimed result write is bounded by `_STATE_DRAIN_TIMEOUT` even uncancelled: past it the worker finishes detached under the `_abandoned_state_writers` hold, `done` is set and the flag lands late or not at all, so a wedged filesystem holds the run, its lane slot and its parent for seconds, not until the run deadline. While a claimed run is not yet `done`, `settle_before_delete` answers `pending` (the DELETE route's 409 `completion_delivery_pending`), since its report does not exist yet. A whole answer a stop got to first claims nothing and counts no success, so the stop owns its ending: under a reap in flight the tail records nothing and `_run` writes the reap's ending with the reap-echo arm's own record (`_record_reap_ending`: neutral for a user Stop or a parent end, a failure naming the deadline otherwise) and leaves the report to the reap, its record naming how far the answer got (`SubagentInfo._answer_finished`, set by the tail: "the run was stopped as it finished its answer" after a complete event, "the runtime was torn down before the run finished" for a stream that just stopped, which also classifies as a normal end of turn; `test_a_reap_in_flight_names_whether_the_answer_had_finished`). The reap-owned report still hands the parent a finished answer: when `_answer_finished` is set the completion (`_compose_subagent_completion`) keeps the stop's outcome and error but carries the answer, named as finished rather than as a partial, so a run that completed under its reap never reaches the parent as only a stop (`test_a_finished_answer_a_reap_got_to_first_reaches_the_parent`); a user stop no reap has reached yet records the neutral stop, since `cancel()` stamps `user_stopped` synchronously before it awaits its reap (`test_a_user_stop_no_reap_has_reached_yet_records_the_neutral_stop`); a run another path already ended keeps that record and counts no success (`test_a_run_another_path_already_ended_counts_no_success`). The tail writes no error over an ending another path has recorded (`done`, an error a failed child under `on_child_failure=fail_parent` or an expired wait stamped, a Stop or a parent end) and adds no generation-failure warning to an ending another path owns (`limit_bail.ending_owned`, read once before the tail's first ending write), so that ending survives a stream that completes or ends before the stop's cancel lands; output kept after a generation failure is still flagged partial, and the result is still the run's whole processed text, which replaces the streamed copy a Stop keeps in case the stream never ends (`test_subagent_run_turn_owned_ending.py`). A stream that fails under a reap in flight that is not a Stop or a parent end still records its own stop, as the shutdown contract needs for a turn `close_all` cancels (`test_subagent_shutdown_close_all_race.py`). None records `result_complete` (see Gateway Restart Reconciliation). Recording a bare `done` there let the reap's record guard skip, so a deadline-stopped run was reported completed and cleared its session's failure count (`test_a_deadline_reap_that_got_there_first_owns_the_ending`). The per-turn usage row is read synchronously and appended on a task held in `_report_tasks`, so no ending waits for it and `cancel_all()` drains it within its report bound.
- Explicit handshake: `_resume` awaits the ORIGINAL task's full teardown (session release/reset, slot decrement, registry pop) before respawning — never a timed sleep.
- No second process: when that teardown's kill reported a failure, or stopped at `_TEARDOWN_KILL_TIMEOUT` and runs on (`SubagentInfo._kill_unconfirmed`, `_late_kill`), `_resume` waits for the running kill up to the same bound, and when the process is still not confirmed gone (`process_stop_unconfirmed`) it respawns nothing: the run finalizes failed (`kill failed: the first attempt's process was not confirmed stopped, so the run was not started again beside it`) and its tombstone carries `leaked_process` with the first attempt's pid, which the next start ends. A recovery that would have succeeded fails when the first process will not die; two processes on one conversation is the worse failure. A continuation of a finished run in that state answers `conversation_busy` (`_conversation_busy`), after `continue_conversation_async` waits for a running kill up to the same bound (`test_subagent_no_rerun_beside_live_process.py`). A process group that ends by itself within a second of its leader's exit is no such failure (`process_identity._group_emptied`), so a run whose last children were still exiting stays free to continue. A reap (a Stop, a deadline, a parent end, or one a shutdown cancels) whose kill was refused or never decided sets `_kill_unconfirmed` the same way, so its continuation is refused too (`TestAReapWhoseKillFailsHoldsTheConversation`). That hold lives in memory, so after a gateway restart `continue_conversation_async` reads the `leaked_process` mark off disk instead (`_leaked_process_holding`): a run on the conversation whose recorded pid is alive and passes the startup sweep's identity check (`is_recorded_process`), or whose identity cannot be read, answers the same `conversation_busy`; a dead pid, a pid reused by a later process, or a mark with no pid frees it, and without `/proc` a live pid holds until the startup sweep drops the mark (`test_subagent_continue_beside_leaked_process.py`).
- The original task ends CANCELLED: after scheduling the recovery, `_run`'s CancelledError arm re-raises (its finally still runs and reports nothing while `_recovering`). A waiter holding the original task handle therefore sees the cancel (`await task` raises `CancelledError`, a `wait_for`/`timeout` that fired raises `TimeoutError`) instead of a clean completion while the run has moved to `"{id}:recovery"` and has not yet acquired its session. `_resume` waits with `asyncio.wait`, which is indifferent to how the task ended. The terminal arms (user stop, shutdown, spent one-shot, tool-activity suppression) still return normally.
- Slot re-acquisition: waits (bounded, `_RECOVERY_SLOT_WAIT_SECS`) for free capacity; the slot claim and `create_task` are ATOMIC (no await between) so a concurrent `_drain_queue` cannot overshoot `max_concurrent`. The dispatcher honours the same invariant from its side with reserve-then-commit: when `spawn_impl` stops at the store claim (`ClaimPoint`) it has ALREADY taken the slot (`_running_count += 1`, stagger token) synchronously, the claim is awaited on the writer thread, and the re-entry (`_claimed=`) consumes that reservation instead of counting again; a claim the store refused or could not take, or a refusal at re-entry, releases it (`release_reservation`). So nothing admitted during the await -- a `spawn`, a `resume_grant`, a recovery re-acquisition -- can take a slot the dispatcher is about to use.
- Shutdown-reachable: the pending `_resume` task is registered in `_tasks` under `"{id}:recovery"` so `cancel_all()` cancels it; a cancelled recovery finalizes the record terminally and never respawns. This arm is report-free (no finalize claim is taken), and a record it terminalizes never carries a done-but-unreported hold — holds are armed only at a report's done-flip, which this arm's `not info.done` guard proves never ran — so `batch_reports_in_flight` cannot strand on it.
- Failed recovery (no slot / teardown timeout) still fully finalizes: `subagent_done` emitted, tombstoned, delivered via `on_done`.
- Replay-safety at respawn: when the first attempt streamed partial text, the respawned prompt is prefixed with `_CANCEL_RESUME_PREFIX` so the model continues instead of restarting (the prefix also gates on `tool_count` as defense-in-depth, though the side-effect gate above means a tool-activity run never reaches respawn). A bare original prompt is re-sent only for a zero-activity first attempt.

## Reaper Loop

`start_reaper()` launches a periodic loop (60s interval) that force-kills subagents exceeding their captured `timeout_secs` deadline, measured from `_exec_started`. A run that is not executing is measured on its registration age instead. Parked before its first start (at spawn approval, or approved and waiting for admission into startup) it has captured no deadline and is bounded by the live default. Between the two attempts of a context-overflow cancel recovery, which clears `_exec_started` before the replacement waits for capacity, it keeps its captured deadline, so a reload during that wait cannot cut it. The reap record names that same deadline. Defense-in-depth for cases where `asyncio.wait_for` fails to fire due to event-loop saturation or orphaned tasks; the wrapper and the reaper enforce the same value for a given run.

- `_reaper_loop`: sweeps every 60s, calls `_force_reap` on expired agents
- **taskq pump** (`OrphanStallMonitor.taskq_pump`, facade `_taskq_pump`): `start_reaper` runs it once after `taskq_boot_dispatch` (building the manager's `DependencyCoordinator` from `agent.dependency_*` over the admission store, `capacity = _max_concurrent`, and running `coordinator.rebuild()` after `open_default_store` ran `WaitLedger.rebuild()`), every sweep re-runs it as the backstop, and every run that parks on a wait calls it. One pass = `admission.taskq_expire_waits()` (wait deadlines) + `coordinator.tick()` (due scopes) + a one-shot `loop.call_later` re-armed at `coordinator.next_deadline()`, so a scope is woken when it is due, not on the next 60s sweep. The coordinator is registered process-wide (`taskq.dependency.register_coordinator`) for the main chat's read of scope schedules. Terminal runs call `coordinator.forget(id)` from `_run`'s finally (a finished probe is the scope's recovery signal) and withdraw any pending resume entry.
- **Dead-runtime waits** (`RunEventCoordinator._release_dead_runtime_waits`): every sweep, before the per-agent pass, releases each run parked on a wait whose own `AcpSessionProvider` reads dead, to fail with what that provider's `ensure_ready()` raises (*Transient Retry (mid-stream 5xx) and dependency waits*).
- `_force_reap`: ONE reap per run -- the first caller runs it (`_reap_once`) behind a per-run future in `_reaps_in_flight`, settled on every exit; a second stop path arriving while it is pending (a dashboard Stop racing a deadline reap, a parent-end cancel racing either) joins that future (shielded, so a cancelled joiner leaves the reap untouched) and returns once the record is final -- written, audited, the report released: `_reap_once` settles the join there, not when the report's delivery returns, because that delivery is an unbounded shield over a parent injection capped at `_ON_DONE_TIMEOUT` (20 min) and the joiner may be a Stop request or the reaper's own sweep, which must not stand behind one run's delivery once the kill is decided and written -- and a caller arriving after the reap finished finds `_reap_started` set and does nothing -- because two reaps over one run both retained, reset and killed, and a failed kill was appended to the record twice while only the first reap published, so the record on disk and the completion the parent received disagreed. A Stop that joins stamps nothing (`cancel()` leaves `user_stopped`, `_reap_reason` and `_stop_origin` alone once `_reap_started` is set): the record follows the FIRST stopper, and `outcome` reads `user_stopped` directly, so a late stamp would publish a claimed deadline failure as a neutral stop. Then, under the key's ENDING FENCE (`process_identity.ending_fence` → `SessionManager.ending_key`, raised synchronously before the first await and held through the record, the audit and the release -- the cron reaper's shape, and its second consumer): take the process handles (every process the key names) → reset with 30s timeout → SIGKILL fallback on a hang, a raised reset or a survivor → name a start past its spawn door (`process_identity.spawn_in_flight` → `SessionManager._spawn_in_flight`, read after the passes with the fence still up) → mark done → audit on the kill's result → fire `subagent_done` WS event. While the fence is up a claim or a cold start under the key -- a queued `spawn_continue` on the conversation key, a parent turn re-claiming it -- is HELD at the door of `get_or_create` and lands only once the run is recorded, and a start already inside `provider.start()` when it went up (nothing published for the snapshot to see) is refused at registration, its provider hard-killed by the allocation path, its call allocating again after the lift; the audit names it and says `failed`, while the record leaves it out (`run_kill.without_fenced_start`, as for a cron job). The continuation hold stays until the refused start's reservation is gone and its process tree is seen to have exited (the tombstone keeps `leaked_process` for the next start to reconcile) (`subagent_manager/fenced_start.py`, through `_late_kill`); one still up at `_TEARDOWN_KILL_TIMEOUT`, or whose start recorded an unconfirmed close (`_kas_shutdown_unconfirmed`), stays held. A start that was already refused and hard-killed during the passes is still named on the record (`…; kill failed: a cold start under the key was past its spawn door when the run was ended (fenced: <reason>); not signalled`), since nothing reads that kill back. Nothing is left running with nothing to reclaim it (the run's own teardown is skipped once `reaped` is set; the idle sweep skips a held session; the startup-stall reap fires exactly while such a start is in flight). A session manager without the fence (a test double) is not fenced: the passes and their post-pass read are the whole answer. **The force-stop path records what actually happened to the process, in the cron reaper's vocabulary** (the two paths must not diverge): `_sigkill_session(session_key, handle)` returns `None` once the process group has been signalled or there was nothing to kill, and otherwise the failure it hit — the broadcast guard's refusal of the group (`ValueError: kill_process_group: refusing …`), a group kill that raised with no pid-scoped fallback landing (`PermissionError`; on Windows a pinned tree drain that raised or could not pin a pending tree, since the drain is the only tree walker there and nothing signals the root alone), a live pid whose identity cannot be confirmed as the run's (no start id recorded, or none readable now), or an error in the kill path ahead of the signal — and never raises, because its caller owns a teardown it must still finish. `_force_reap` folds that into the run's error text (`…; kill failed: <reason>`, appended after its own synthesis and before the tombstone; a user stop keeps `outcome == "stopped"` and gains the text; the joined field is held to `MAX_ERROR_DETAIL_LEN` at retention by `process_identity.with_kill_failure`, the one spelling of the suffix both supervisors write (the cron reaper's `last_error` goes through the same call) -- the reason keeps at least `KILL_FAILURE_RESERVE_LEN` and the run's error is trimmed to make room, because a failed Windows `taskkill /T` carries one stderr line per process the run spawned and the error it joins may already fill the bound) and audits `reaper_force_kill` as `failed` rather than `reaped`, with the reason on the row's `kill_failed` metadata (held to `MAX_ERROR_DETAIL_LEN`). **A record another arm wrote ahead of the kill's decision is re-written only while that arm left the report to the reap**: the run whose stream died under the reap's reset (the reap-echo arm, finalize token not taken) gets the failure appended and its tombstone re-written under the same cause before the reap publishes; a run that finished on its own inside the window and published ITS OWN report (`_run` took the finalize token) keeps the record it delivered -- re-writing it left the tombstone on disk saying `failed` against a completion the parent had already received, with nothing to re-reconcile the two -- and the failure lives on the audit row and in the log; `_teardown_run_session` (the run's own `finally`) audits `run_finally_force_kill` as `failed` rather than `sigkill` with the reason in the row's `error`, AND, for a run that did not complete, folds it into the run's record ahead of the report: the failure joins `info.error` through `process_identity.with_kill_failure`, and a tombstone the run's own arm already wrote (an error, a timeout, a cancel) is re-written under its cause with the failure in its `detail`. **A run whose `outcome` is `completed` when its teardown's kill fails keeps its clean record, by design**: the failure is NOT joined into `info.error` (which would make `outcome` read `failed` and replace the result the parent receives with `Error: …; kill failed: …`), so the parent gets the completion and its result, and the failure lives on the `run_finally_force_kill` audit row and in the log -- the same rule the reap applies to a run that completed before its kill decided (`_reap_once`, below). The parent's completion therefore does not say a process was left standing; only the audit does. Such a run has no tombstone yet and gets none here, so its folder stays in orphan reconciliation until the parent acknowledges the completion (a restart that drops a queued completion re-delivers it); the teardown sets `SubagentInfo._leaked_process` instead, and the report's acknowledged delivery (not queued, not digest-held, not an injection the gateway gave up on -- `_report_undelivered`, which returns normally from `_on_done`) writes the `delivered` tombstone with `leaked_process: true` and the run's `outcome`, a leaked-process record distinct from an undelivered result -- the plain `delivered` branch requires `_leaked_process` unset as well as an empty error, because the completed run's error is empty; every tombstone this path re-writes, and every one the reap writes after a failed kill, carries the same flag. The tombstone ends the run, so `list_orphans` skips it and the next start does not announce the completion a second time; the flag is what that start reads to end the survivor, and `prune_stale_tombstones` keeps a flagged folder until it clears (see Gateway Restart Reconciliation); a teardown CANCELLED inside its reset, probe or signal (a gateway shutdown cancelling the run task) records the undecided kill the same way (`…; kill failed: CancelledError: the teardown was cancelled before its kill decided`) before re-raising, unless a reap started and owns the record (it consumed the retained handle before cancelling, and its own arm names the kill), because the gate below is released by the `finally` whatever the teardown did and a clean record there published a success and a `delivered` tombstone over a process nothing had stopped; the report the run's `finally` spawned AHEAD of this teardown waits on `teardown_done` (set in that `finally` whatever the teardown did; the wait is a grace of `_RESET_TIMEOUT + _TEARDOWN_REPORT_GRACE`; the teardown's reset half is bounded by `_RESET_TIMEOUT` and its kill half -- the survivor probe and the fallback's executor hops, sequential over every handle and queued behind whatever closes are wedged there -- by `_TEARDOWN_KILL_TIMEOUT` (20 s, held below the grace less the bounded tree walk), past which the kill is recorded as not confirmed (`…; kill failed: the kill had not decided 20s after the reset; not confirmed`) like any failed kill -- the bound ends the teardown's wait, not the kill, which runs on as a task the manager holds (`_report_tasks`, drained by `cancel_all()`) so every handle it has not reached yet is still signalled (`test_the_kill_bound_ends_the_wait_not_the_kill`); once that kill decides, a second `run_finally_force_kill` audit row (metadata `late: true`) records its real outcome, and a kill that ended every process drops `leaked_process` from the record and, off the loop, from the tombstone, so the run folder is pruned on its TTL instead of at the next start, while a failed one keeps the flag for the next start (`test_a_kill_that_fails_after_its_bound_keeps_the_process_for_the_next_start`) -- so an ordinary teardown decides inside the grace; `test_a_kill_that_never_decides_is_bounded_inside_the_reports_grace`) BEFORE it reads the record, so the `subagent_done` event, the completion the parent receives and the delivered-or-not decision all see the kill's outcome -- and a wait that runs out with the kill still undecided publishes the record with the kill named undecided (`…; kill failed: the teardown had not decided its kill 60s after the record; not confirmed`), never clean: `outcome` reads `failed`, `mark_delivered` is skipped, and the teardown's eventual decision joins that record, where a clean publication wrote the `delivered` tombstone that the decision could never re-write and the survivor was recorded nowhere; a run that claimed its completed ending (`_ending_claimed`) keeps its finished answer in that completion, as it does when a shutdown cancelled its teardown before the kill decided: `_compose_subagent_completion` opens with the sentence naming the answer complete with only the process stop unconfirmed, ahead of the error so a wave line's 400-character cut keeps it, then the answer; a wave's failure line names its `result.txt`, and the injection-failure notice says the answer finished. An incognito or temporary run writes no `result.txt`, so it names none: its kept answer travels whole in its wave line, completed or not, and in the injection-failure notice, followed by `KEPT_ANSWER_CUT_NOTE` when the completion keep cut it (`test_a_transient_wave_member_carries_its_answer_not_a_missing_file`, `test_a_transient_finished_answer_travels_in_the_notice`), so the parent never loses finished work to an unconfirmed kill while the record still reads `failed` (`test_a_finished_answer_whose_kill_outlives_the_grace_still_reaches_the_parent`); a run that did not complete and whose process the kill left standing reads `outcome` `failed` and skips `mark_delivered`, and a completed one is delivered with the `leaked_process` flag, where publishing first handed the parent a clean completion and a `delivered` tombstone that hid the process from reconciliation for good. Nothing to kill is not a failure — no pre-reset handle, no usable pid, a leader already exited or recycled at either read or gone at the signal itself, whose tree is gone too — and keeps `reaped` / `sigkill`. **The kill handle is taken BEFORE the reset, retained under the run's id, and is the only thing that names the process**: `SessionLifecycle.reset` pops the session from the map under its lock before the awaits that can hang, and the common shape is the run's own `finally` being the reset that hangs while the reaper (a deadline, a user Stop) arrives to act on it — so a handle the reaper took before ITS reset would see an empty map. Both callers therefore go through `_retain_process_handles(agent_id, session_key)` immediately ahead of their reset, which returns EVERY process the key names at that point, the run's own first, each as a kill handle (pid, recorded start id, the process group it leads while its identity holds, child records — `kiro_crew.process_identity.ProcessHandle`, read by `process_handle_of`, which also reads the harness pid off an owned `Popen` when the provider has no client-recorded pid): the entry the other path RETAINED in `_process_handles` under the run's id before its own reset, every session the session manager is tearing down under the key (`SessionManager.tearing_down`, the list in pop order, for a reset started outside the two paths -- two teardowns can hang under one key when a cold start registered a successor while the first hung and the successor's own reset popped it too, and each is a process of its own; each entry is a `session_lifecycle.TornDown` record and the kill handle is the entry's `handle`, the identity captured AT THE POP -- never a re-read of the popped session, whose pid the hung teardown clears in its own awaits with the process still standing, so a snapshot that read the record as a session named no pid, dropped the teardown's process, and recorded `reaped` over it), and the session still live under the key — the run's own, or a successor a cold start registered during the other path's awaits, which the reap's reset pops too and which is therefore verified and killed on its own handle, read now, before the reset pops it (preferring either alone would leave the other's process unrecorded); distinct processes only -- one pid under one start id is one handle however many sources name it, its child records and captured group the UNION of every source's reading (`process_identity.add_handle`: the entry the other path retained names the children the client had recorded then, the live session's handle names the ones recorded since, and keeping the first reading alone dropped the later children from the sweep while the record said `reaped` over them), while the same pid under two DIFFERENT start ids is two processes and BOTH handles are kept (the later reading names the live successor the pid was handed to, the only identity the kill can verify and signal; the earlier names a leader that exited, and what it left behind is reached only through that handle -- on Windows the exact-tree cleanup pin reserved under (pid, old start id), keyed by identity and so still pending beside the successor, on POSIX the group id the leader led; keeping only the stale handle let the successor run on under a `reaped` record, replacing it with the later reading let the old tree run on under one) -- and a session with no recorded pid names no process. What the path holds is recorded back under the run's id, so the other path finds it on its miss; the map is read once, there, and never after a reset — a session under the key afterwards is a successor registered during the reset's awaits, whose teardown is its own. The entry is cleared once the path holding it has decided (the handles were consumed by the kill, or the survivor check found the processes gone); the run's `finally` clears in a `finally` of its own, so a teardown the reaper cancels mid-reset leaves nothing behind. **The snapshot is not the last word: each reset runs under a caller-owned teardown scope** (`process_identity.teardown_capture` → `SessionManager.teardown_scope(on_pop=…)`, the one definition the cron reaper uses too) whose hook takes the handle of the exact session the reset pops, in the same registry-lock hold as the pop -- because a cold start (a queued `spawn_continue` dispatching as the run's record flips) can register a successor under the key between the snapshot and the pop, and it is THAT session the reset then pops and hangs on: unnamed by the snapshot, so a fallback fed the snapshot alone killed the stale process and recorded the run `reaped` while the successor ran on. The kill set (`process_identity.kill_set`) is the snapshot plus the popped session's handle, one per process incarnation (keyed by the handle, never the pid; a popped handle EQUAL to a snapshot handle is the same incarnation read later and its child records and group join that entry rather than being dropped with it); the scope is handed to `reset` only by a manager that has the torn-down table (`tearing_down(key)` answers a list -- a scope is a hold on that table), so a double that answers every attribute produces no scope, gets the plain call, and the snapshot alone applies, as for a manager without scopes; a popped session with no recorded pid that the snapshot NEVER SAW (`_sessions_under`, the session objects compared by identity) is a process the run cannot name -- a cold start registered after the snapshot and still spawning -- and is a named kill failure (`process_identity.POPPED_WITHOUT_HANDLE`: `the session the reset popped had no process handle yet; not signalled`), never `reaped`; one the snapshot DID see names no process now as it named none then -- a provider that runs no process of its own, a client already reset -- and is nothing to kill, because calling it a failure audited every such run's ordinary teardown as `failed`. Several candidates are killed one by one (`_sigkill_sessions` → `process_identity.kill_each` over this manager's `_sigkill_session`) and their failures joined with `; ` into the one record (`process_identity.join_failures`, the joiner the kill itself and the cron reaper use). The glue -- kill set, capture scope, the kill loop, the joiner, the fence, the spawn-in-flight read -- has ONE definition in `kiro_crew.process_identity` for both supervisors; what stays here is the single-handle kill (`_sigkill_session`: this manager's log prefix, and the seam its tests drive) and the record the failure lands in. **The kill and the survival check are `kiro_crew.process_identity`'s, the one home shared with the cron reaper, so the two paths cannot diverge**: `_sigkill_session` hands the handle to `process_identity.kill_verified_process` (with the client's child helpers resolved through `session.child_process_helpers` at call time), which reads the root's start id (`platform_compat.get_process_start_id`, the recycling detector) against the recorded one both before anything reads through the pid and again immediately before the signal — not through the child verifier, which denies a root that has no recorded basename — and, for a pid whose identity does not read, asks `platform_compat.pid_exists` (on Windows the exit-code-confirmed `OpenProcess` + `GetExitCodeProcess` probe, because a start id reads back for an EXITED process while any handle to it is open). A leader found gone at any read, or at the signal itself, hands the decision to its TREE: on POSIX the group it led is signalled by the id retained while it was alive once a verified member vouches for it, an empty group is nothing to kill, a live group that cannot be verified as the run's is a failure, and a child the walk itself found under a leader that exited before the signal is named in the failure, unattributed and not signalled (it was read through a pid that may not have been the run's any more), never `reaped` over, as is each still-running descendant of a verified recorded child that no record names (walked from that child before the signal, since a gone leader's tree cannot be walked from the leader); on Windows a pending exact-tree cleanup pin is drained and only a completed drain is a kill. A reset that returned — `True`, or `False` for a key the other path had already popped — is not proof the process is gone (its own shutdown can fail without raising out of it; a `False` one stopped nothing), so both callers ask the handle afterwards (`process_survived_async`, the probe run off the loop as the cron reaper runs it: gone only on evidence — no usable pid, or a leader that is gone by identity AND exit-code-confirmed liveness whose tree is gone too; an existing pid whose identity cannot be read, or a gone leader whose tree still stands, still stands and the kill then decides) and run the fallback for a survivor, whose outcome is what the record says.
- **Startup ends at a runtime PID or at the first answer on the run's own session -- never at an opened stream, and never at a co-tenant's frame.** A provider may create its child process lazily from `stream()`, so a missing PID before the first response is not proof that execution never started -- but an opened stream that has yielded nothing is not proof of progress either. `_leave_startup` stamps `_first_stream_started` (and, on a first turn, wakes the queue) at the two moments the backend is shown to have answered the prompt: the first frame out of the stream that is addressed to THIS session, taken on the raw frame so a completion withheld for in-place recovery counts; and a dependency verdict on the prompt (`_yield_for_dependency`), the step that also takes the durable row from `starting` to `running`. The same provenance test gates the stream's `running` mark (`ensure_running_marked`), so the durable row and the in-memory startup state leave `starting` on one predicate. A `runtime_global` frame -- an ownerless frame a shared runtime fanned out to every co-tenant (`fanout_no_owner`, below) -- is another tenant's traffic and ends neither. So a stream that opens and hangs before any answer keeps the run in startup (`_in_startup`) and reapable (`TestStreamOpenIsNotProgress`) -- once per execution: after a first answer or a dependency park, a later stream of the same execution that hangs is outside startup and is bounded by the run's ordinary deadline; a roster broadcast from a co-tenant leaves it there (`TestOnlyThisSessionsFrameIsItsAnswer`, driven through a real `AcpRuntime` reader loop and a real `AcpSessionHandle`); and a start parked on a provider throttle before its first frame is out of startup for the whole wait, which its dependency scope bounds and ends in its own error (`test_a_throttle_before_the_first_frame_ends_startup_at_the_park`). **Which starts this governs:** the startup predicates read the marker only while `_pid` is None, and every AcpRuntime-backed start records the PID its runtime reports before its stream opens (a runtime reports one from spawn until its process is reset, and a session is created only on a spawned runtime) -- `get_pid` after `get_or_create` on the dedicated path, `runtime.pid` in `_bind_shared_handle` on the shared path (`TestAPidEndsStartupBeforeTheStream`) -- so for those the startup window closes at the PID and never reaches the turn's first frame. The first-answer edge is the startup exit only for a provider that publishes no PID at acquisition. For such a provider the window IS a first-output budget: the recorded live turns in `test/fixtures/acp_frames/` (kiro-cli 2.21.4, the KAS 0.63.3 relay, claude-agent-acp 0.76.0) open with model output -- a tool-call chunk or an `agent_message_chunk` -- and carry no turn-start frame; `_kiro.dev/metadata` yields no event. The startup reap's error and the reaper's warning name how many `runtime_global` frames the start received while in startup (`_startup_cotenant_frames`), so a start that saw only co-tenant traffic reads apart from one whose stream stayed silent. The marker and that count reset for every recovery execution; the startup watchdog may reap only a subagent with no answer on its own session, no runtime PID, and no completed turn. The ordinary wall-clock deadline remains unchanged.
- **A start whose runtime is up but whose first prompt gets no answer is reaped at `_FIRST_PROMPT_SILENT_SECS` (540 s), not at the run deadline.** The startup watchdog stops at the PID, so a runtime that finished its handshake and then wedged on its first prompt would otherwise run to the full `subagent_timeout_secs`. `OrphanStallMonitor._is_first_prompt_silent` closes that gap: `_exec_started` and `_pid` set, `turns == 0`, no `_first_stream_started`, not queued for a start permit (`_gate_wait_started`), not parked on an approval, not running its `AgentSpawn`/`UserPromptSubmit` hooks (`_prompt_hooks_running`, which idle-stall skips too), and the activity clock `last_activity` still for longer than the window. `_note_startup_progress` restarts that clock when the PID is recorded, so a long `session/new` handshake is never charged to the first-prompt window, and the prompt hooks restart it when they end, on every exit. The startup watchdog (`_is_startup_stalled`) skips a run while those hooks run and subtracts their time (`_prompt_hooks_secs`, per attempt) from its clock. The reap uses the same `startup_timeout` cause and death-log path; its error reads `Runtime launched but its first prompt got no answer within 540s` because a PID is recorded. The window is the same for every model, never keyed on a model id: a model that reasons before its first answer can be silent for minutes (405 s was measured for one on KAS, which sends no frame meanwhile), so a runtime truly wedged on its first prompt is reaped between 540 s and about 600 s after the clock last moved (the sweep's interval, `_REAPER_INTERVAL`, plus the sweep's own work, on top). The window ends one sweep before the turn's stale window (`watchdog.stale_window_secs`, 600 s by default): there the session handle's watchdog cancels a turn that got no frame and whose model it cannot see working (an UNKNOWN reading; one it sees thinking waits `model_silent_probe_secs`), and the run re-sends the prompt (a `stale_recover` completion, up to `STOP_RECOVERY_MAX_RETRIES` times), and that completion is the run's first event of its own, so this check would never fire. A deployment that sets the stale window at or under 540 s gets that in-place recovery first; between 540 and 600 s either may come first. Pinned by `TestFirstPromptSilent` and `test_reaper_sweep_reaps_a_runtime_that_never_answers_its_first_prompt`.
- **The startup deadline is fixed; the clock pauses while queued.** `_is_startup_stalled` compares `now - _exec_started - _start_queue_wait_ms` against the bare `_startup_deadline` (the reaper measures it on the monotonic twins `_exec_started_mono`, `_gate_wait_started_mono` and `_start_queue_wait_mono_ms`, so a wall-clock step cannot reap a start) however many other agents are `_in_startup`. Its size follows the start budgets instead, and covers every phase the clock RUNS through: `_STARTUP_HANDSHAKES` (two) rounds of the spawn's own `initialize` budget (`_INITIALIZE_TIMEOUT`, one window that also holds a scoped spawn's systemd scope admission, see [acp-client.md](acp-client.md#scope-admission)) plus `agent.session_start_timeout_secs`, then the late-start collector's wait (`agent.start_collect_timeout_secs` plus its grace), plus a launch margin, never below `_STARTUP_TIMEOUT_SECS`, read from the live config snapshot. The `initialize` term is what keeps the watchdog from reaping a start whose own budgets have not expired, because one clock spans spawn, `initialize` and `session/new`; it counts twice because a retried start runs two rounds (the companion spawn's dead-runtime retry, the spawn's one re-derive retry, a resume whose runtime died respawning before `session/new`, a re-projected claim). The watchdog stamps that value onto each start clock it sees, so a config write moves only the windows of starts that begin after it. The crowd is handled at the two ends of the start, not in the deadline: the clock pauses while the start is queued for a permit -- at all three start queues on the dedicated path (cold-start semaphore, spawn admission, `session/new` gate), on the shared path at the gate and, when it needs a companion runtime, at that runtime's per-parent lock and its spawn's admission; `_gate_exit_reset` adds each wait to `_start_queue_wait_ms` -- so the deadline measures time spent starting until the start's exit (its runtime PID, or for a start that publishes none its first answer), and the in-startup population is bounded at admission (`_startup_cap`). The paused total is bounded as well: past `monitoring._START_QUEUE_MAX_SECS` (a capacity cap of its own, not `agent.subagent_queue_max_wait_secs`, which bounds only a memory deferral before the start) the run is reaped as "Never started: start queues saturated", because a start parked behind holders that no watchdog bounds (a cron run, a workflow stage, the task runner, a pool fill) otherwise waits with its clock paused until the run's own `subagent_timeout_secs` ends it -- which reports the turn deadline rather than the queue that held it. That holds while `subagent_timeout_secs` is above the cap, as the default is; a run configured at or under it ends on its turn deadline first. The deadline is deliberately NOT pressure-aware (no term per other agent in startup): with queue time uncharged and the crowd bounded there is no evidence that a healthy start misses the base deadline, and a term sampled at sweep time against a clock spanning the whole crowded period would not be monotonic -- it would shrink as the crowd drained and could reap at one sweep an agent the sweep before had left inside its window. The reaper's warning names the in-startup population, as diagnostics only. Pinned by `test_subagent_startup_pressure.py` and `test_subagent_startup_watchdog.py`.
- **Terminal completion is arbitrated by FOUR separate guards, not by `reaped` alone.** Two paths can finish a subagent — `_force_reap` and `_run`'s `finally` — and between them there are four distinct one-time concerns. Arbitrating them with `reaped` plus `done` satisfies two while breaking a third (duplicate delivery when the marker was set late; a lost outcome when it was set early and the reaper was cancelled; a lost outcome when the claim was handed back to a run that had already exited; and finally **no reporter at all plus a leaked concurrency slot** when the report claim is gated on `not info.done`). The guards are:
  1. **`info.reaped` — classification.** Was this a deliberate reap? The cancel-recovery scheduler reads it, and the marker MUST precede the intentional cancel (see the intentional-cancel rule above) or an unexpected-cancel respawn fires on the run being killed.
  2. **`if not info.done` — the terminal RECORD.** Error synthesis, failure stat, tombstone, cost. First-arrival-wins, so it is never written twice (pinned by `test_subagent.py::TestOnDoneTimeout::test_force_reap_skips_tombstone_when_already_done`).
  3. **`_release_slot(info)` — SLOT accounting.** A one-shot token per `SubagentInfo`; the winner decrements `_running_count` once and drains the queue. Deliberately independent of both flags above: inferring slot ownership from `done` or `reaped` produced a double decrement in one interleaving and none at all in another. A leaked slot permanently starves the spawn queue, which matters far more at the 60-100 concurrent agents the scale work targets. The cancel-recovery respawn **re-arms** this token when it re-admits a slot (`_running_count += 1`), because the respawned run occupies a fresh slot and needs its own release. A `queued` record never holds a slot (admission registers a fresh, unqueued record when it takes one, and the records left `queued` are a waiting row's and a queued stop's terminal record), so `_release_slot` returns False for it on every terminal path.
  4. **`_claim_finalize(info)` — REPORT ownership** (`subagent_done` + the `_on_done` injection, plus wave-digest settling and the result.txt TTL bookkeeping). Granted to exactly one caller; contains no `await` so the check-and-set is atomic on the loop. It does **not** consult `info.done`. It returns False while `_recovering` *without consuming itself*, so a pending respawn is not reported done and its respawned run can claim later.
- **A claimed report is atomic, not merely exclusive.** The claim alone still lost outcomes when the claimer was cancelled mid-report. `_report_terminal` therefore runs on a strongly-referenced task under `asyncio.shield`, spawned by `_run` **before** its teardown awaits so the task is already live wherever a cancellation lands; the caller still receives `CancelledError` while the report completes. `cancel_all()` drains outstanding reports with a bounded timeout and then **cancels and gathers** any straggler, so none is left invoking `_on_done` against tearing-down state or killed by a closing loop. Because the awaiter is shielded, shutdown is bounded by that drain rather than the `_ON_DONE_TIMEOUT` injection cap. Enforced by `test_subagent_reap_race.py`.
- **Finished-run deletion waits for its report.** Explicit finished-run deletion (`settle_before_delete`) first waits for any active terminal-report task of that run, then records the panel dismissal and removes the record.
- **An undelivered report abandoned at shutdown is made RECOVERABLE, not silently dropped.** The terminal record — including the tombstone — is written before delivery is attempted, and a tombstone is exactly what `list_orphans()` uses to EXCLUDE a folder from the next start's reconciliation. So cancelling a still-pending report at the drain deadline would leave an outcome that was never injected *and* invisible to the only path that could still inject it. `cancel_all()` therefore performs the protected tombstone cause read and conditional
`clear_tombstone(id)` together on a worker thread for each report it cancels,
re-admitting that agent to the next start's orphan reconciliation (which finds
`result.txt` and re-delivers). The off-loop read gets the bounded Windows sharing
retry; a report whose owner is queued keeps its marker even when the cause read
returns nothing, so a stopped queued row cannot become dispatchable. A nonqueued
owner also keeps a readable `queued_stop` marker, while an unreadable marker
follows the prior clear path so an undelivered completion stays recoverable. The
clear renames `tombstone.json`
to `tombstone.cleared.json` through `atomic_write.replace_with_retry`, so a brief
Windows sharing hold gets the bounded retry without sleeping the event loop. A late terminal-record writer already runs off-loop and uses the same clear. The clear renames instead of deleting the tombstone, and the next tombstone write with no `outcome` of its own carries `outcome`, `died`, `leaked_process` and `taskq_attempt` from that file exactly as it would from a tombstone, then removes it; only `tombstone.json` excludes a folder from `list_orphans`, so a stopped run comes back as stopped and a process its kill left standing stays listed by `list_leaked_processes` (pinned by `test_subagent_cleared_tombstone_carry.py`). Extending the drain to `_ON_DONE_TIMEOUT` instead was rejected: it would hold gateway shutdown for up to 20 minutes on one wedged injection, which is the exact failure the bounded drain exists to prevent. Only reports cancelled **before** `_on_done` returned are re-admitted — `info._reported_to_parent` is set the moment the injection returns, so a cancellation in the later teardown/tombstone waits cannot cause a duplicate delivery on restart. A run the shutdown itself ends writes no such record when it is persistent, its folder was written (`SubagentInfo._folder_seeded`, set where `create_agent_folder` succeeds, so the shutdown reads nothing from disk), it was not stopped by the user, and its parent is a dashboard chat or a channel conversation with its tab open (a `dashboard:` or `dashboard_` key, or a channel session key, `messaging.link.is_channel_session_key`, that `has_dashboard_surface` reports open; a cron, subagent or task-review parent never qualifies): its report could only queue in that slot's memory or start a turn the shutdown refuses, so the arm that ended it asks `_leave_for_next_start_impl` (`subagent_manager/run_lifecycle.py`), which sets `SubagentInfo._left_for_next_start` in place of the tombstone that arm would write, the report skips `_on_done` and marks nothing delivered (a wave member's held siblings are stashed on it only inside `_on_done`), and the next start's orphan sweep announces the run in the tab as cut off by the restart, with its `spawn_continue` hint when its conversation survived. The rule holds in each arm of `_run` the shutdown can end a run through. `cancel_all` cancelling its task ends it in `_run`'s cancel arm. A run whose cancel-recovery is still pending (`_resume_guarded` in `subagent_manager/cancellation.py`) asks the rule in both arms: `cancel_all` cancelling the recovery ends it in the report-free `CancelledError` arm, and a cancel recovery whose respawn cannot happen while `close_all` runs ends it in the failure arm, whose report then skips the parent; a context-overflow or session-not-found recovery that fails closed there is the run's own give-up and keeps its `error` tombstone and report. While `cancel_all` still waits on an await before it cancels the run tasks (an in-flight reap, a follow-up watcher, a dropped follow-up's announce), `close_all` can end it first: cancelling its turn (`drain_active_turns` sends `session/cancel` and the prompt ends with stop class `cancelled`, so `_run_inner`'s tail ends it), killing its process (`_close_one`, so the prompt raises `AcpProcessDied`), or refusing its session start or resume (`SessionClosingError`); the last two reach `_run`'s general error arm. When kiro-cli never acks that cancel and the runtime outlives it (a shared runtime whose kill the turn's tenancy refuses, or a kill that lands after the session handle's cancel grace, at least 10 s), the session handle ends the turn itself on `STOP_REASON_CANCEL_UNACKED` (`error: cancel unacked`, stop class `failed`). That is the drain's cancel left unanswered, so the tail passes its stop reason to the helper, which leaves the run only on `cancelled` or `error: cancel unacked`; any other failed or stalled stop keeps its `error` tombstone. Two shutdowns reach the helper. The gateway's sets `SubagentManager._shutting_down` in `cancel_all`. The in-app restart (`_restart_gateway` in `dashboard/handlers/updates_apply.py`, behind `POST /api/restart`, `POST /api/restart/when-idle`, the overnight update and the bind-address refresh) saves the slots, runs `close_all`, calls `cancel_all` after its bounded wait for the turns `close_all` cut to unwind, and re-execs, so `_shutting_down` is still False while `close_all` ends a run there; the Slack restart command closes the sessions in the same order. So the helper also reads the session manager's `final_drain_started` (`_closing` without an owned update pause, set as `close_all` begins), compared `is True` so a test double's attribute never reads as a final drain. An update pause closes the manager too, but it resumes, so a run its refusal ends keeps its tombstone and report. `process_shutdown_requested` is not the test: its `shutdown_event` is set before `_shutdown` saves the slots, a window in which a run's report can still be saved with its slot. An outcome the run reached itself is reported now, with the tombstone its arm writes: a result, a failed or stalled stop, its deadline, a context-overflow or session-not-found give-up, a turn or escalation limit, and an ending a reap owns. A run a reap has begun ending (`_reap_started`, set before the reap's first await; `reaped` is set only just before the reap cancels the task) keeps its tombstone, which that reap re-writes if its kill fails, and its report, whichever arm the shutdown ends it through, as the cancel arm's `reaped` guard leaves a run the reap has cancelled to the reap: the gateway's `cancel_all` cancels in-flight reaps first, but the in-app restart cancels none before its `close_all` ends, and a reap whose kill then fails re-writes a `leaked_process` tombstone onto the run (`_reap_once`), so a run left for the sweep would be neither reported nor announced. Each arm reads the surface registry as the dashboard last published it, and no shutdown step drops a tab from it first: the registry changes only in `_sync_dashboard_slots`, which republishes `_slots`, and no step of `_shutdown` removes a slot; nor does `_restart_gateway` before its exec (its slot save and `wait_for_unwinding_turns` pop none, and a grep of its broker and pre-exec stop modules finds no `_slots`). The tail and the error arm run inside the same `_stop_services_and_sessions` gather as the cancel arm, since `cancel_all` gathers every run task before it returns. In the in-app restart they run in the run's own task while `close_all` runs, and its `cancel_all` after that gathers them within `GRACEFUL_SHUTDOWN_SECS`; a run whose arm the exec still beats (that wait cut at its bound) writes no tombstone either, so the next start's sweep finds it as it finds a run a crash cut off. A channel tab is back before that sweep's notices go out, because the next start holds them for the channel reconciler's first complete pass (below). A user stop, a channel parent with no tab open (its report goes to its thread), and any other kind of parent keep the tombstone and the report. A tab the next start does not rebuild (its activity is older than `dashboard.restore_window_minutes` and it is neither pinned nor in a folder, or `dashboard.surface_channel_sessions` is off) is not there for the sweep, which then sends that run's notice to the owner DM digest. Pinned by `test_subagent_turn_resilience.py::test_a_shutdown_cancel_under_a_tab_is_announced_by_the_next_start` and `::test_a_shutdown_cancel_under_another_kind_of_tab_is_reported_now`, and for `close_all`'s endings by `test_subagent_shutdown_close_all_race.py::test_a_run_close_all_ends_while_cancel_all_waits_is_left_for_the_next_start` and `::test_a_run_whose_session_start_the_closing_manager_refuses_is_left_for_the_next_start`, with its `_keeps_its_tombstone_and_report` tests for a failed stop, a deadline, another kind of parent and a user stop; for the in-app restart by `::test_a_run_the_in_app_restart_ends_is_left_for_the_next_start`, for the unanswered cancel by `::test_a_turn_the_drain_cancel_leaves_unacked_is_left_for_the_next_start`, for a pending cancel-recovery by `test_subagent_shutdown_pending_recovery.py`, and for an update pause and a reap in flight by `::test_a_run_whose_start_an_update_pause_refuses_keeps_its_tombstone_and_report` and `::test_a_run_a_reap_is_ending_keeps_its_tombstone_and_report_when_close_all_ends_it`.
- **Every reporter goes through the claim — including cancel-recovery failure.** There are more terminal paths than the two obvious ones: when a cancel-recovery respawn cannot happen, its `except` arm also finalizes the agent. Firing `subagent_done` and `_on_done` there directly, gated only on `done`/`reaped`, would let a reaper racing a failed respawn deliver the outcome twice, so it takes `_claim_finalize` like every other reporter and reports through the shielded helper (which matters because `_force_reap` cancels that very task). `_resume_guarded`'s CancelledError arm writes only the RECORD and deliberately never reports — during shutdown the drain owns delivery.
- **The reaped marker and the recovery cancel precede every `await` in `_force_reap`.** The session teardown yields for up to `_RESET_TIMEOUT` (longer on the SIGKILL path); with either after it, a recovery task whose bounded handshake expired inside that window would observe `reaped == False` and respawn the run being killed — tools executing after a user Stop, strictly worse than a duplicate report.
- **The reap's report exists before any point the reap can be cancelled at, and publishes only once the record is final.** A gateway shutdown runs `cancel_all()`, which cancels the reaper task while `_force_reap` awaits the reset or the fallback kill after it -- and, beside it, every reap running OUTSIDE the reaper task: a dashboard Stop or a parent-end cancel each run `_force_reap` as a task tracked in `_reap_tasks` and awaited in the caller's own task (so the caller's cancellation still reaches the reap), and `cancel_all` cancels and gathers those first, because a reap the shutdown never touched sat in its hanging reset with its report waiting on a gate nobody released until the gateway's shutdown budget (`GRACEFUL_SHUTDOWN_SECS`, 10 s, in `gateway_shutdown_budget.py`) hard-exited the process ahead of the report drain (`_REPORT_DRAIN_TIMEOUT`, 30 s, in `subagent_parts/run_limits.py`) (the tail also tolerates a gate the drain already cancelled: nothing is released, the report's ownership is dropped, and the drain's `clear_tombstone` has re-admitted the run to orphan recovery). By then the reset has usually already killed the run's runtime, so the run's reap-echo arm has written the record and the tombstone and left the report to the reap. A report the reap launched only after that window was a report no cancellation point inside it could reach: a `CancelledError` let straight out left nobody to report, and the tombstone already on disk excluded the folder from the next start's orphan recovery — the completion was gone for good. So `_force_reap` spawns the shielded report task FIRST, before its reset and kill awaits, strongly held in `_report_tasks` (drained by `cancel_all()`, re-admitted to orphan recovery if that drain has to abandon it), gated on a future it resolves at the end: `True` once it holds the finalize claim and the record is written (the payload is built from `info` only then, so the parent is never told the run was reaped before the kill decided), `False` when the claim went to another path that reports instead (the run finished on its own inside the window) — a dismissed task is disowned from `_report_owners` before it is released, so its silent exit latches no delivery failure. The teardown awaits sit in a `try` whose `CancelledError` arm treats the kill the reap did not get to decide as a FAILURE the record names (`…; kill failed: CancelledError: the stop was cancelled before its kill decided`, audited `reaper_force_kill` = `failed`, never `reaped`: the process may well be alive), marks `reaped`, cancels the run task, writes the record and the tombstone, releases the report, and only then re-raises — without awaiting the report, since the caller is inside `cancel_all()`'s own gather and a shielded await there would hold shutdown for the injection cap the drain exists to bound. Pinned by `test_subagent_force_stop_audit_reports.py::TestAStopCancelledMidTeardownStillReports` (a cancel inside the reset, one inside the kill, and one landing before the run's own stream has died).
- **The report trails teardown.** Spawning the report ahead of teardown opens a window: publishing before the session is torn down handed the parent a completion that could not name a process the teardown's kill then failed to end, and writing the "delivered" tombstone before then hid that survivor from orphan reconciliation. The report therefore waits on a `teardown_done` event (set in `_run`'s `finally`, so it fires even under cancellation, and bounded so the report can never wedge) BEFORE it builds its payload: the `subagent_done` event, the parent's completion and the delivered-or-not decision all see the teardown's outcome (a kill the run's `finally` could not deliver is decided by then: on a run that did not complete it sits in `info.error` and the run is not marked delivered, and a completed run carries `_leaked_process`, so its `delivered` tombstone keeps `leaked_process`; a kill still undecided when the wait runs out is named in `info.error` on any run, so such a completion reads `failed`). A reaped or recovery-failed member still settles its **siblings'** digest holds, since those siblings' results did reach the parent even though this member's did not. On the dashboard routes the report's own settle and `mark_delivered` are no-ops by design: `_subagent_done` defers the delivery bookkeeping — the completed member's own tombstone AND any held wave siblings — to the parent's CONSUMPTION of the announce via `_defer_queued_delivery` (the content-keyed slot ledger + `_delivery_queued`), on the queue branch settled by the drain and on the direct-injection branch by `_arm_queued_delivery_settlement` armed on the injection task. A bare `_on_done` return is a local routing success, not evidence the parent received anything; an unconfirmed hand-off leaves the debt parked and orphan-recoverable rather than tombstoned.
- **A synthesized reap error names only the cause the observed state supports.** The wall clock fires at the configured deadline, but a run parked on a never-answered spawn approval has reached no execution deadline: `turns == 0`, `_pid is None`, `_exec_started is None`, and the dashboard's approval window is still open. So `_force_reap`'s error synthesis tests `_awaiting_approval and _exec_started is None` **first** and reports the unanswered spawn approval, before the `startup_timeout` and generic-deadline arms. The predicate is captured **above** the intentional cancel, because the flag's owner clears it in a `finally` the cancel schedules; reading it at the record site would hold only while no `await` sits in between.
- `_sigkill_session(session_key, handle)`: best-effort SIGKILL when graceful reset hangs or did not end the process; acts on one pre-reset handle only (`_sigkill_sessions` runs it per candidate and joins the failures), returns the failure it hit instead of swallowing it (contract in the `_force_reap` bullet above). It releases the run's own lease first, then passes the runtime-ownership gate (`authorize_runtime_kill`) and the teardown barrier ([runtime ownership](runtime-ownership.md)); a gate refusal (another session's lease or a tenancy) or a barrier refusal (a tenant arrived after the gate allowed) sends no signal and is returned as a kill failure, so the record never says the run was reaped
- After decrementing `_running_count`, `_force_reap` calls `_drain_queue()` so the freed slot immediately starts a queued spawn. Normal completion pumps the queue via its `finally` block, but that block is gated on `not info.reaped`; a reap sets `reaped=True` and decrements the count itself, so without this explicit drain a queued spawn would sit stranded until an unrelated agent finished or a new spawn arrived.
- Wired up in `slack/gateway_runtime/subagent_wiring.py` after `SubagentManager` init

### Idle-Stall Detection

The main-agent watchdog stack (`tool_stall_suspect_secs`) does **not** govern subagents; `_maybe_flag_stall(agent_id, info, now)` (called from the reaper sweep) is their equivalent. It does, however, consult the *same* liveness oracle (`acp/liveness.py`) — see the attribution note below. Each **session-scoped** stream event calls `_touch_activity(info)`, which updates `info.last_activity`, clears a prior `stalled` flag (re-emitting `subagent_stalled {stalled: false}` when work resumes), retires the agent's oracle and bumps `info._stall_gen`. `info.last_activity` is (re)initialised to `_exec_started` at the top of `_run_inner` so a queue / spawn-approval wait is never counted as idle.

Event kinds are NOT the discriminator: the same `EVENT_SUBAGENT_LIST` also reaches a session through the routed KAS sub-agent lifecycle path (`_handle_kas_subagent`, off a `session/update` frame), where it IS that session's own progress -- excluding by kind would falsely badge a working KAS agent. Provenance is carried instead: `AcpRuntime._reader_loop` sets `JsonRpcMessage.fanout_no_owner` when it fans an ownerless frame out to MORE THAN ONE registered session (a lone session is the sole owner, so it stays unmarked), the dispatch loop copies that onto `AcpEvent.runtime_global` for the notice kinds such a frame yields (the roster, the compaction, clear and agent-switch notices, the steer echoes; the MCP registration notifications use the stricter must-name-this-session test; a `session/update` is routed by its `sessionId`), and `_run_inner` skips the refresh only for a `runtime_global` event. Everything else stays fail-open: an event kind the dispatch switch does not special-case still counts as activity, so a new session-scoped kind can never invent a false stall.

Why the exclusion exists: `_kiro.dev/subagent/list_update` carries no `sessionId`, so the runtime broadcasts it to *every* session queue, and under `agent.session_sharing` one roster notification lands on every co-tenant subagent's stream. Counting it as activity refreshed `last_activity` for a whole batch of wedged subagents at the same instant and cleared their badge, so the badge flapped and the reported `idle_secs` measured time since an unrelated agent's roster churn.

Per sweep, for an agent that has actually started (`turns > 0` or a live `_pid`) and is **not** blocked on a human approval prompt (`_awaiting_approval`) or running its prompt-start hooks (`_prompt_hooks_running`):
- `idle` is read on the monotonic clock (`idle_since_activity` in `subagent_parts/run_record.py`, as the first-prompt watchdog reads it), so a host sleep, which moves only the wall clock on Linux and macOS, is not counted as silence. The reconnect snapshot (`build_subagent_snapshot`) computes its `idle_secs` with the same helper, so a stalled card's span does not jump to the slept time on a reload.
- `idle > _stall_idle_secs` and not already flagged → consult liveness (below), and unless the verdict clears it, set `info.stalled = True`, emit `subagent_stalled {stalled: true, idle_secs}` (surface-only; the card shows a "no activity" warning), and append a record of the slow command to `~/.kiro/crew/subagents/slow_commands.jsonl` for later analysis (rotated at 1 MiB keeping one previous generation, `.jsonl.1`, so total disk stays bounded at ~2 MiB; a reader wanting full available history must consume both generations).
- A retry ends a stall: `_fire_event` clears `info.stalled` and `_stall_suspect_at` when it fires `subagent_retrying` or `subagent_recovering`, so a reconnect snapshot (which replays `info.stalled`) cannot put the older stall back over the retry, and the reaper needs two fresh sweeps to flag the agent again. The card keeps the same rule: a stall frame or stalled snapshot clears `retrying`, a retry frame clears `stalled`. A finished run ends a stall too: the done frame clears the card's `stalled`, `idleSecs` and `stalledAt`, so the Activity list does not sort a finished card with the stalled ones.
- Detection is **surface-only**: `_maybe_flag_stall` never terminates the agent. A genuinely-hung subagent is closed by the user from the UX (per-row stop → `spawnDelete` → `SubagentManager.cancel(agent_id)`, or header Stop-all). The wall-clock reaper at `_TIMEOUT_SECS` remains the only automatic terminator; a `DEAD` liveness verdict deliberately does **not** escalate to a kill, because that would be a change to reap semantics rather than to the signal.

#### Liveness attribution (why idle time alone is not the detector)

Idle time cannot separate a wedged tool call from a slow, silent one, so the flag is gated on a liveness verdict. Attribution is per-CHILD, not per-runtime-PID: the subagent event loop records the in-flight tool's dispatch snapshot (`_inflight_tool` — the trusted `is_shell`, the command, `tool_name`, dispatch time, taken from the same `AcpEvent` the main agent's `ToolCallState` is built from), and `_stall_verdict` hands it to a per-agent `LivenessOracle`. Calls dispatched in parallel finish in any order, so each is kept by toolCallId in `_active_tool_calls` until its terminal result (`completed`, `failed`, `cancelled` or `refused`), and `_inflight_tool` is the most recently dispatched call still running: a file write returning beside a `wait` hands the slot back to the wait instead of emptying it, the same rule `AcpSessionHandle` applies to the main agent. A native child's call, seen only through its permission request, is judged but never enters the set, because its results never reach the sub-agent's loop; the agent's own next terminal result moves the slot off it. Each prompt starts with the set empty, so a call an earlier turn never closed is not handed the slot later. With `is_shell` set this takes the oracle's shell-child branch, which cmdline-matches a live descendant and then tracks that pid. The fragment key is cut from the command TEXT, not from the cached input as rendered: the dispatch layer caches a dict tool input as its JSON rendering, so `match_fragment` decodes the `command` value back out of it (`_command_text`, the same decode the interactive-command classifier reads) before taking the longest quote-, backslash- and newline-free fragment. A key cut from the rendering would straddle the `\n` escapes, so a multi-line command would match only when its longest line is its first — every other line's fragment begins with the stray `n` of an escape that no real cmdline contains — and a working sub-agent would read `no matching shell child` for the whole run of a long command. The program-name fallback (`first_program`) reads the input as cached, so for a JSON-rendered input its first token is the opening brace and the weaker key is deliberately empty: that key is shared by every child of the same interpreter, under a shared runtime other sessions' children too, and a wrongly tracked child's exit would read as this command's death.

This is what makes the verdict meaningful even though **session-sharing subagents share the parent's runtime PID**: the match keys on the command, not the runtime. A whole-subtree aggregate would be useless here — it is dominated by kiro-cli's own background socket/keepalive traffic, so a `sleep`-only subagent reads as "working".

Verdict → action:
- `WORKING` — an attributable live child, so the agent is progressing: **not** flagged (suspicion stays open so the badge appears as soon as that child stops).
- `DEAD` / `STUCK_INPUT` — positive evidence of a wedge, so it flags **immediately**, skipping the two-sweep confirmation that exists to dampen guesses. That skip is **withdrawn whenever the runtime is session-shared** (see the third bound below), because the trust it assumes is exactly what a shared runtime removes — the parent session is always a co-tenant of that process, so a lone subagent is no safer than one with siblings.
- `UNKNOWN` — no attributable evidence (no tool in flight, a non-shell tool with no child to match, unreadable `/proc`, or a refused executor): falls back to idle-time-only with two-sweep confirmation.

The one non-shell tool that is attributable is the kirocrew-core `wait`. Its declared-duration contract (`ToolCallState.declared_wait_verdict`, shared with the main-agent oracle) reads only the call's own `seconds` and dispatch instant, so `_stall_verdict` answers it directly, with no `/proc` walk: `WORKING` until `min(seconds, WAIT_TOOL_MAX_SECS) + WAIT_TOOL_SLACK_SECS` has elapsed, then `UNKNOWN`. The reaper selects it by the adapter-authored identity (`ToolCallState.is_trusted_wait`: `mcp_server_name` is `kirocrew-core` from a provenance-verified frame and `tool_name` is `wait`, bare or server-qualified such as `kirocrew-core___wait`), never by the model-authored title, because this verdict is exempt from the ceiling below. opencode sends no server field and names the call only by its fused tool id, so on a run whose provider is opencode `ToolCallState.identity_of` reads that frame's own title: exactly `kirocrew-core_<tool>` with kind `other` and no `_` in the tool half, which no other server's tool fuses to. Its `tool_call` carries `rawInput: {}`, so the run loop takes the declared seconds from the call's first `tool_call_update` that names them (`_note_tool_update`) and counts the duration from that update, after any approval the call waited on, and the permission request for the same call keeps the identity already read. A project's own opencode tool or plugin registered under that exact id would also read as the wait; it runs inside opencode with the harness's own trust, and the contract it gets is this verdict alone, ending at its declared duration plus slack. pi and claude also send no server field and name the call only by a fused `mcp__<server>__<tool>`: pi in the frame's own title (kind `other`), claude only in the adapter's `_meta.claudeCode.toolName` (`AcpEvent.claude_mcp_tool_name`, never the title). On those providers the run loop hands `identity_of` the servers the session gave the harness (`AcpClient._harness_mcp_server_names`), and the pair is read only when `kirocrew-core` is one of them, the tool half holds no `__` and starts and ends with no `_`, and, on pi, which writes every server character outside `[A-Za-z0-9_]` as `_`, no other of those servers spells as `kirocrew_core`. So `kirocrew_core`, `kirocrew-core-x` and `kirocrew-core__x` never read as Crew's server. A tool that pi's own extensions or claude's own config register under exactly `kirocrew-core`'s name reads as the wait in the same way as on opencode, with the same bounded contract.

Four bounds keep this honest, and each exists for a failure that was observed rather than imagined:

- **`_SUPPRESS_CEILING`** — a `WORKING` verdict only suppresses while `idle < _stall_idle_secs * _SUPPRESS_CEILING`. Attribution is not infallible: two siblings running *similar* commands under `session_sharing` can cmdline-match the same child, so a wedged agent could read `WORKING` for as long as its sibling's child lives. Unbounded that would convert a case the idle-time-only path DID badge into a permanent false negative — worse than a spurious badge, since the badge is self-clearing and a missing one is not. Past the ceiling the badge wins, so misattribution costs latency, not the signal. The trusted `wait` contract is the one exception: it cannot land on another session's process and it ends by itself at its declared duration plus slack, so its `WORKING` suppresses past the ceiling.
- **The wedged skip is withdrawn under a shared runtime.** The same fallible match runs in the other direction: a `DEAD` reading can describe *another session's* child that exited, and because `DEAD`/`STUCK_INPUT` normally bypass the two-sweep confirmation, that would raise an immediate badge on a healthy agent — defeating the dampening that keeps the badge trustworthy at 60-100 agents. Granting one path immediate trust in a signal the ceiling exists because it is unreliable is incoherent, so when `info._session_sharing` is set the wedged verdict earns its badge the same way a guess does: by holding across two sweeps (~60s). **The gate keys on the flag, not on a sibling count.** `_create_shared_session` puts the subagent on the **parent's** AcpRuntime — one process hosts everything — so `info._pid` is the parent's process and the parent's own tool children are descendants of it too. `_live_shared_count` iterates the subagent registry and therefore cannot see the parent, so an earlier `_live_shared_count(pid) > 1` form left a *lone* session-shared subagent on the fast path while it could still cmdline-match the parent's child and flag the instant that child exited. Since a shared runtime always contains the parent, "could this match belong to someone else?" holds for every session-sharing agent; only a dedicated-process subagent (`session_sharing` false, or an effort or model pin that takes its own process) keeps the immediate flag.
- **The walk is offloaded, never inline.** `check_tool` is a synchronous `/proc` walk (`iter_descendants`, plus `os.readlink` on `/proc/<pid>/fd/*`, which can block on the very wedged fd being investigated) and the reaper runs on the same event loop that serves every chat turn. It is submitted through **`consult_offloaded` (`acp/liveness.py`) — the one shared guard, not a local mirror of it**: the same helper the main-agent watchdog reaches via `AcpSessionHandle._consult_oracle_offloaded`, so `SubagentInfo` supplies the `_consult_future` its `ConsultFutureHolder` protocol requires and a fix to the guard lands on every caller at once. The guard owns submission-inside-the-guard, exception retrieval attached at submission, the bound (`OFFLOADED_CONSULT_TIMEOUT_SECS`, 10s) via `wait_for(shield(...))`, at most **one outstanding walk per holder** so a permanently wedged read cannot leave a new blocked worker behind on every sweep, and degrade-to-`UNKNOWN` on any failure. Failure mode to be aware of: consults are awaited serially within a sweep, so if many agents cross the idle threshold while their `/proc` reads wedge, a single sweep can stretch toward N×10s and delay the wall-clock reap for the other agents in it. Bounded and unlikely (one walk per agent, later sweeps short-circuit on the in-flight guard), but it is the cost of doing this in the sweep rather than out of band.
- **Generation counter.** The awaited verdict is discarded (`superseded mid-consult`) when `info._stall_gen` moved during the walk — i.e. activity, a final tool result, or the next dispatch retired the snapshot it was submitted for. Without this the walk's own latency is enough to flag an agent that has resumed working, and `DEAD`/`STUCK_INPUT` skip two-sweep dampening, so a stale one would flag instantly.

The snapshot is retired only on a terminal result: **`tool_final`**, or a `failed`, `cancelled` or `refused` status (`TERMINAL_TOOL_STATUSES`). `EVENT_TOOL_RESULT` is also emitted for non-completed progress updates (`_dispatch` sets `tool_final = status == "completed"`), and treating one of those as the end of the tool would drop attribution mid-command — degrading exactly the long silent command this detection exists to judge. `acp.client` gates on the same field. On each retirement the oracle is replaced via `fresh()` rather than mutated, so a walk still running against the previous command cannot write its late sample into the next tool's baseline.

KAS reports native subtask dispatches in `EVENT_SUBAGENT_LIST`. A roster scoped to
this run retires each matching dispatch whose `status.type` is terminal, using its
`dispatch_call` liveness key. The same tracker hands off the judged slot. A change
of the judged call retires the oracle as for an ordinary terminal result. A runtime-global
roster, a progress row, or a row without a matching key leaves tool attribution alone.

The verdict and its evidence are recorded in the reaper's log line but are deliberately **not** on the `subagent_stalled` wire: no consumer reads them today (the frontend narrows the payload on arrival and the coalesced batch update forwards only `stalled`), and the event is app-sdk-forwarded, so unread keys would become semi-permanent surface.


The slow-command record (`record_slow_command`, `subagent_persistence_tombstones.py`) is append-only and deliberately NOT a tombstone: a tombstone marks an agent dead and is consumed by orphan-reconciliation / TTL cleanup, whereas a stalled subagent is still running. Fields: `id`, `flagged` (ts), `last_tool` (redacted), `tool_count`, `turns`, `idle_secs`, `elapsed_secs`, `parent_session`, `session_sharing`.

`_awaiting_approval` is set around **both** human approval awaits — the mid-run tool approval in the `EVENT_PERMISSION_REQUEST` branch (reset in `finally`, which also refreshes `last_activity`) and the pre-execution spawn gate in `_spawn_with_approval` (also reset in `finally`) — so a slow approval never looks stalled. It is cleared when the run goes on without the answer and set again while the run waits for its open cards at a turn's end. The two are told apart by `_exec_started`: it is set for the mid-run prompt and `None` at the spawn gate, which is what lets the reaper name the right cause (see Reaper Loop).

A run blocked in its own `spawn_sub_agents` wave is not flagged either while a child it started (`parent_session_key` equal to the run's own session key, `conversation_key` or `subagent:<id>`) is running and not itself stalled (`OrphanStallMonitor._waits_on_moving_children`, keyed on the in-flight call's trusted tool name as `taskq_child_registered` is): the children stream on their own sessions, so the parent's silence is their work. Once no child is moving, idle time decides again from a fresh two-sweep suspicion.

### Running-card progress events

`subagent_tool` is fired on **`EVENT_TOOL_CALL`** (not only `EVENT_PERMISSION_REQUEST`) — kiro-auto-allowed tools surface only as informational `tool_call` updates, so this is the sole progress signal a simple/read-only task emits. Payload carries `{tool, tool_kind, turns, tool_count}`; `info.tool_count` increments per observed tool call. The `subagent_snapshot` reconnect payload (`dashboard/ws.py`, built by `build_subagent_snapshot()`) also carries `tool_count`, `stalled`, and — only while stalled — `idle_secs`, recomputed at replay time from `last_activity` (clamped at 0, omitted entirely for a healthy agent) so a reloading client recovers progress/stall state including the span that justifies the stall badge (a transition-only WS signal always needs a matching snapshot field).

**A refined call title renames its card row.** On a backend whose capability record says `refines_tool_call_titles` (`ACP_BACKENDS_TOOL_TITLE_REFINEMENT`: claude and pi), `_run_inner_impl` also fires `subagent_tool` on **`EVENT_TOOL_CALL_UPDATE`**, through `subagent_manager/card_tool_titles.py`: claude-agent-acp names a call first by its tool's generic title ("Terminal", "Read File") and sends the real title in a later `tool_call_update` ([claude-code-provider](claude-code-provider.md), *A Crew-spawned subagent's card*). The frame is `{tool, turns, tool_count, tool_call_id, is_update: true}`, its title and id redacted, and it moves no count. `CardToolTitles` sends one only for a call the card lists and only with a new, non-empty title; it remembers at most `MAX_LISTED_CALLS` calls, by title digest. `info.last_tool` and the card's `lastTool` take the title only while the call is the newest. The card renames the entry the id names wherever it sits, since parallel children's calls interleave, and lists one naming no entry it holds by the timeline rules below. Above the scale coalescer's threshold a refinement never overwrites a buffered call: one of the same call renames it and goes out as the call, without `is_update`; a refinement never merges with a frame of another call, so the buffered entry is sent first; and a call frame drops a buffered `is_update` of the same call. kiro-cli is not a member. The run's audit record and its PostToolUse hook match keep the call's first title (`_pending_tools`). Pinned by `test_claude_subagent_card_tool_titles.py`.

**A finished call's input and result reach its card row.** On a call's terminal `EVENT_TOOL_RESULT` (`tool_final`, or a status in `TERMINAL_TOOL_STATUSES`: the test the run's PostToolUse hooks use), `_run_inner_impl` fires `subagent_tool_result` through `subagent_manager/card_tool_results.py`: `{tool_call_id, input?, output?, status, duration_ms}`. The id is redacted as the `subagent_tool` frames redact it, so the card finds its row. `input` is the call's latest non-empty input (claude sends `rawInput: {}` on the call and the real input in a `tool_call_update`) and `output` the terminal result's, else the latest progress result's; each is redacted whole, then cut to 2,000 and 4,000 characters (`INPUT_CHARS`, `OUTPUT_CHARS`), a cut one ending in `…`, and an empty one is left out. `status` is the terminal status verbatim (`failed`, `cancelled`, `refused`, ...), `completed` when only `tool_final` says the call ended. `duration_ms` runs on the monotonic clock from the call's `tool_call` for an auto-allowed call and from its approval for a gated one. A progress result sends nothing, and neither does a native KAS child's finished call (`acp.kas_child_finished`), which is not an `EVENT_TOOL_RESULT`. The same row, with the call's title (`tool`, cut as the input is), is kept in `SubagentInfo.tool_calls` (the newest 50, `KEPT_CALLS`) and, while the run's memory mode is `persistent` at that write, appended off the loop as one JSON line to `tool_calls.jsonl` in the run's folder. Every 50th such write of the run (`SubagentInfo.tool_call_appends`, counted on the run so it holds across turns) rewrites the file to the kept rows instead, through `_replace_in_run_folder`, so a held run's file stays under 100 lines. A failed write is logged at debug, the write never creates the folder, and the file goes with the folder. `GET /api/spawn/{id}` returns them as `tool_calls`: the kept rows of a run the manager holds, else the file's newest 50 (a bounded tail read that skips a line that is not a JSON object; a record on a path `is_sensitive_path` flags is not read, as the run's `result.txt` is not), each title, input and result redacted for the reader as `thinking` is, off the loop: a held run's rows in one `asyncio.to_thread` hop, a run on disk's read and redaction together in one. Neither the reconnect snapshot (`build_subagent_snapshot`) nor the MCP `spawn_status` answer carries them. The card attaches the frame to the newest row its id names (`sseSubagentToolResult`, on a copy of the run under another `subagent:` key too) and drops one naming no row, never creating a card. Pinned by `test_subagent_card_tool_results.py`.

**What the card does not show of a claude run.** The card draws the run's tool calls, permission requests, refinements, text and its own thinking. When the run's own agent uses the Agent tool, that call's refined title, the child's task, is the card's tool line, and the child's calls arrive as ordinary `tool_call`s, listed and refined like the run's own. The child's roster and text (`EVENT_SUBAGENT_LIST`, `EVENT_SUBAGENT_ACTIVITY`), its thinking and its compaction draw nothing, since a managed card has no field for them; each still refreshes the run's activity clock.

**A nested run's cards draw in its root chat's tab.** A run spawned by another sub-agent has `subagent:<id>` as its parent, a key no tab shows. Admission stamps `SubagentInfo.root_session_key` from the spawning run's record (a running continuation on the parent key first, then the run the key names; that run's root, else its own parent; the parent's own key for a child of a root session), so every run in a tree names the chat the tree started from. Its per-run frames (`_subagent_event` in `slack/gateway_runtime/subagent_wiring.py`) and its reconnect replay (`build_subagent_snapshot` and the managed `subagent_done` replay in `dashboard/ws.py`) carry `subagent_event_slot` of that root, so the whole tree lands in one panel. The live view of a window a run drives shows in that same tab: `SubagentInfo.computer_use_since` stamps the run's first such call, and `subagent_computer_use` and the snapshot's `computer_use` announce it there ([computer-use](computer-use.md#the-window-a-sub-agent-drives)). A dedicated-process run's `file_send` card (`/api/outbox/notify`) goes to the same root tab (`_subagent_parent_session_key` in `dashboard/handlers/files.py`), and to its parent's when the run carries no root. A retry, a continuation asked from the run's own parent, and a queued row carry the root the run was admitted with (`_root_session_key`, beside `_depth`), so dismissing the parent meanwhile does not move them. One with no root to carry (a run folder records none, so a run restored after a restart, or a continuation whose record has left the manager) gets the root admission reads from its parent, as a fresh spawn does. The root chat's Stop all (`cancel_for_parent`) also stops a running nested run whose root is that chat, so a card the panel draws as running is one its Stop all stops, and a nested row still waiting in the window whose `_root_session_key` is that chat, so the slot the stop frees does not start it. Four things stay on the direct parent's key: the `subagent_queued` depth, which the slot list sums per parent (`_published_queued_by_slot`); `spawn_batch_started`, so a wave starts on the slot its `batch_finished` names; the transcript card and LLM notice a `subagent_injection_failed` appends to the parent's tab; and `subagent_status`, which the dashboard does not read and whose `agents` are the direct parent's children. A nested run's spawn and tool prompts are raised in the root chat's tab (`_approve` in `slack/gateway_runtime/turn_approvals.py`), while the slot Trust they are checked against stays the run's own parent key, so the root chat's Trust does not answer them. When the root lookup names no tab (the run on the parent key is unknown, or its root is a channel or cron session with no open tab; a `dashboard:` root always names its tab), a tool prompt is raised on no tab, so only the global approvals feed shows it, and a spawn prompt on the parent's `subagent:` key, which is when the client holds a second copy of the card there: `sseSubagentSpawn` drops that approval copy when the run's own spawn frame lands, a reconnect's `sseSubagentSnapshot` keeps a copy still awaiting its approval as the run's one card (the replay lists a run from admission, before its approval) and otherwise drops it the same way, and `sseSubagentDone` ends any copy of the run id still live under another `subagent:` key, so the run counts once. All three touch only copies under a `subagent:` key, which no tab is named: a workflow step's spawn is approved in the tab of the chat that started the run (`_spawn_parent_slot`) while its frames carry the step's own `wf:` key, and that tab keeps its card. `sseSubagentDone`'s cross-slot fallback never adopts a `subagent:` copy, so a nested spawn rejected on its parent's key still draws its finished card in the root chat when a reconnect replays it. The durable replay a replacement gateway runs does not carry nested runs: a sub-agent session keeps no crew log of its own, and a run folder records only its direct parent's key.

An incremental progress frame **creates** the panel entry when the client holds none for the id it names, rather than being discarded. The store's incremental reducers (`sseSubagentTool`, `sseSubagentStalled`, `sseSubagentRetrying`, `sseSubagentBatchUpdate`, `sseSubagentBatchChunks`) resolve through `upsertSlotSub` (`website/src/store/chat/subagents.ts`, the sub-agent reducer family the `website/src/store/chatSlice.ts` facade composes into the chat slice), which returns the existing entry or mints a minimal one (`status: 'running'`, empty `task`/`agent`, filled in by any later frame that carries them). This is required because these frames are the only evidence the panel receives between one `subagent_spawn` and one `subagent_done`, and `clearSubagentsForSnapshot` keeps only `pending` entries across a reconnect — so an agent already running at that moment has its entry discarded while every frame it has left is an incremental one, and a reducer that refused to create would leave it invisible for the rest of its run. The prototype-pollution contract is unchanged: `upsertSlotSub` refuses a poisoned slot or id via `isUnsafeKey` and routes any write through `safeKey`, so such a frame creates nothing. Reducers that only act on an existing card (`markSubagentApproving` and `sseSubagentToolResult` decorate it; `fillSubagentToolCalls` decorates and adds rows to it) keep the read-only `getSlotSub` and still require one.

**Tool-call timeline.** `sseSubagentTool` and `sseSubagentBatchUpdate` also append each frame's `tool` to the card's `toolCalls` list (`recordToolCall`, newest last, capped at `SUBAGENT_TOOL_CALLS_CAP` = 50), with the frame's `tool_kind` as the row's `kind` (a refinement frame keeps the row's kind; a managed run's kept and recorded call row carries `tool_kind` too, so a row read back from `tool_calls` gets it, and an older record without it leaves the row's label underived), and the Subagents panel renders it as a "Tool calls" list beside the output instead of the single overwritten `lastTool` line. Both `subagent_tool` fire sites in `subagent_manager/run_turn.py` (`_run_inner_impl`) carry the call's redacted `tool_call_id`. A gated call fires twice with the same id (once from `EVENT_TOOL_CALL`, once from the permission request), so a frame naming the newest entry's id replaces that entry rather than listing the call twice; a frame with a different id is a new call even when `tool_count` did not move, which is the case for a backend child's permission request (counted only at approval). A frame with an id that follows an entry with none (the row a replay seeds from `last_tool`) is likewise a new call. A frame with no id falls back to the count (an unmoved count is the newest call's second frame). The list is client-side and live only: it holds what this browser saw since its last connect: a reconnect runs `clearSubagentsForSnapshot` before the replay, so a running card's timeline restarts from the snapshot's `last_tool`, and a card read back from disk after the run has none until its output loads, and that read adds the run's newest finished calls the card does not list, from its `tool_calls` (`fillSubagentToolCalls`, below). A frame with neither id nor `tool_count` (native kiro-cli cards, which `_native_subagent_sync` re-broadcasts on every `list_update`) whose title equals the newest entry is the same activity and is not listed again. It can also be incomplete, because the cap drops old calls and the scale coalescer (`subagent_scale.py`) merges frames latest-wins above its threshold; the card states `toolCount − toolCalls.length` as "N earlier calls not shown" rather than implying the list is the whole run. That count sits in the "Tool calls" heading, outside the scrolling list, because the list follows the newest call and a row at its top would scroll out of view on exactly the long, capped runs it describes; the key is a registered plural (`pluralKeys.json`), so languages that inflect for one take their singular form. Every row drops kiro-cli's `Running: ` title prefix: it is false on a finished call, and the live row is already marked by its spinner, accent colour and `aria-current`. The live row is a running card's newest row until its `subagent_tool_result` arrives or a read of the run fills its status: a row with a status is finished, so a failed newest call shows its failure mark, not the spinner. Once rows sit above the scroll box the inner scroller's top edge fades (a `mask-image` gradient on the bare `<ol>`, inside the solid box, so the box itself never fades) and the clipped row reads as more content rather than a fault. Each row is a disclosure (`pages/chat/SubagentToolCalls.tsx`): collapsed it is one truncated line behind a chevron (`ChevronRight`, turned 90 degrees while open) that shows the label the main chat's tool row gives the same call with no purpose (`rowLabel`: `deriveToolCallTitle` over the title, before the `Running: ` strip because without a kind that prefix is the only sign of a shell call, the call's ACP kind and its input once the row has one, picked by `pickToolLabel` under the "simplified tool names" setting, and a shell command no template fits shows its `deriveShellSummary` digest when that names two or more things; no project directory is passed, so a path reads as its parent and file), with the full title as its hover text, and it opens in place to wrap its full title, the open row drawn in `text-text` rather than the muted colour (the live row keeps its accent); opening one stops the list following the newest call, and the list grows from 144px to 360px while a row it still lists is open. A row is keyed by its call id (the n-th repeat of an id gets its own key, a row with no id its index), so when the cap drops the oldest call an opened row keeps its element and open state and the row that takes its index stays closed. On a managed run's card an opened, finished row shows the call's input and result in the transcript's `ToolDetails` panel (`compact`, `flush`), how long it took, and a status other than `completed` (Failed; Cancelled; Blocked for `refused`), which also marks the collapsed row with a danger glyph. A managed card's row opened with an id and no status (its frame never reached this browser, the card's rows came from a read, or a reload during the run restored a finished newest row without its status) asks `GET /api/spawn/{id}` once, fills the rows by id and adds the calls the card does not list (`fillSubagentToolCalls`): a titled, id-bearing record no row names goes before the first row a later record names, else after the last named row (first when none is named), a row no record names, such as a running call, keeps its place, and the list is capped again; a read with no row for the call (a call still running, which stays the live row) lets the next open ask again, and a failed one shows the fixed `output_load_failed` notice (`ErrorNotice`, inline, at its default blocking level: the read is one the user asked for) with a Retry in the opened row until the row is opened again or retried. A native or engine card's rows open to the title alone. Per-card token figures are not part of this; the Usage page's exclusion of subagent rows is the metrics spec's recorded rule. Decision: [2026-12-17](../../decisions/2026-12-17-a-sub-agent-cards-tool-call-row-opens-to-show-the-call.md).

A dashboard approval refusal and process liveness are separate facts. A terminal
approval response (expired/already decided) immediately removes decision controls,
but remains conservatively active because another browser may already have approved
and launched the same id. A reconnect that finds a spawn approval gone with no known
outcome records the same verdict. The verdict names the request the card was raised
for, its coordinator target (`types/approvalTarget.ts`): a refusal for one request never
withdraws a card that a newer request under the same id raised, and a press on a card
that names no request takes the verdict with nothing sent. The client immediately reconciles against
`GET /api/spawn`, matching the record by run id alone (a nested, cron- or channel-born
run's `parent` is not its tab key): a non-terminal record promotes the card to
running/tool once `awaiting_approval` is false, a terminal record adopts its `outcome`,
and an absent record retires the card as stopped. A row
still marked `awaiting_approval` is the manager's cleanup race, not proof of execution,
so it remains unresolved for the next poll. The progress bar's 30-second sweep that
ends phantom cards (a live card with no live inventory row) matches live rows by run id
too, never by `parent`: a parent filter would mark a launched nested or cron-born run
failed on the poll after it was settled, and "Dismiss done" would then DELETE, which
cancels the still-running task. The reducer compares the slot, subagent id,
and refused approval id before applying the response, so a live spawn frame or a fresh
approval id that arrives during the request cannot be overwritten. A failed inventory
read leaves liveness unresolved and the existing progress-bar poll retries it; the
failure is reported as an error notice in the composer and on the progress bar, never
swallowed. The composer's is a notice of its own beside the refusal, never in its
place: the read fails just after the refusal is shown, and one shared notice would
leave no surface reporting the refusal. The composer drops it after the 8s its
other notices last, or sooner once that card settles; the progress bar clears its own on the next successful
read, or once no gone approval is left, however it settled. A refused poll with no
gone card waiting stays silent, as the phantom-card sweep does. Concurrent
reads for several gone cards (a batch refusal, a reconnect, the Subagents tab opening)
share the one `GET /api/spawn` in flight. Pending
approval counts remain cleared while composer busy state, running counts, tip
suppression, and Reload blocking stay conservative until reconciliation.
The gone verdict belongs to the pending phase only: a real `subagent_spawn` or tool
frame moves the card to running/tool without clearing the marker, so neither it nor
the retired verdict (terminal `stopped` only) may classify a live card; a tool frame
also clears the retired marker, so a launched run that later ends `stopped` reads as
stopped, never as retired. A press
that finds the approval gone is reported once, as status rather than an error (nothing
the user did failed), on the surface that sent it: the composer, or the activity
card whose button was pressed; a press that failed any other way stays an error notice
and keeps its buttons. Every other surface shows only
neutral status: the progress bar states each unresolved row as a liveness check, and a
gone approval found on reconnect was never pressed, so no surface reports an error for
it. The activity card of an unresolved gone approval reads "Checking whether it
started…"; a retired card reads "No record". An absent inventory row proves only that
the gateway holds no record of the id: the run never launched, or it is no longer
retained ([What stays in memory](#what-a-finished-run-keeps-in-memory), a panel
dismissal, a gateway restart). A retired card is not tallied as stopped, shows no run
usage, and "Dismiss done" clears it locally without a DELETE.


### Model Provenance

Every subagent card names the model the run actually ran on, so a model-pinned
review's real model is auditable. `SubagentInfo` carries two fields: `requested_model`
— the EFFECTIVE pin, i.e. the per-spawn `model` OR, when empty, the
`agent.role_models['subagent']` config pin ([model-selection](../common/model-selection.md) is the documented way to pin a
subagent model), resolved once at spawn; `"auto"` when completely unpinned (no
per-spawn model, no role pin) — and `resolved_model`, the id the live
session actually served, read via the provider's public `served_model` accessor
(`_resolved_model_of`, which normalizes the `DEFAULT_MODEL` "auto" sentinel to `""`
= unknown). `resolved_model` is captured at spawn (ACP reports it immediately),
read again on the run's first text chunk and replaced when that read names another
model (covers the CC path, and a KAS start whose pin was answered after the start went
on, so the spawn read named the engine default; a move the engine made is left to its
notice, since the session's field still names the pin after a turn-scoped hop), and rewritten
when Crew's own fallback ladder swaps the session's model (`_record_fallback_model`).
Only two writers set a known value back to `""`. One is that swap, when it lands on a
model the session cannot name (`auto`). The other is a run-time `agent.acp_failover` hop
(`take_runtime_hop`). The model the refused backend served is not the successor's, so the
successor's spawn read or first text chunk fills in its own.

A per-spawn `model` the session will not serve never runs under that name. A
session that withholds its startup pin, and a warm-pool claim that cannot switch
to it once a fresh model list also lacks it, stay on the model they have and record the id in `model_pin_refused`.
Right after the session is acquired, the run reads that record
(`_refused_spawn_pin`) and, for the spawn's own pin, fails with
`model_unavailable` before its prompt is sent. A spawn pin another harness's
model list owns fails the same way. A start that scopes such a pin out against the
session's own advertised list records no refusal, so the run asks the same
`model_scope.pin_applies` question of the session's backend and advertised list
(`_spawn_pin_out_of_scope`). A start that scopes it out earlier records the pin in
`model_pin_scoped_out`: the provider factory's selection
(`KiroCrewConfig.acp_model_selection`, judged on the shared model cache before the
session exists, so a later fresh list cannot contradict it), the same selection on
a shared runtime, and a Strands launch that leaves the pin off its `--model`
argument (Strands advertises no list). The factory keeps its record on the provider,
the shared runtime keeps it on the session handle, and Strands reuses its first
launch's record instead of its replacement `_model`, so a restart, respawn, retry or
reconnect cannot erase the dropped pin. Any explicit launch-time model pick, the
running model included, clears the old record and restores it if that switch fails. The
guard refuses a `model_pin_refused` or
`model_pin_scoped_out` record that names the spawn's own pin, or a pin the run
harness's model list scopes out. Passing the guard does not confirm which model
answered. A refused role pin or routed tier is not judged: that run keeps going on
the session's model.

The resolved id rides the wire as a `model` field on the `subagent_spawn`,
`subagent_done`, and reconnect `subagent_snapshot` payloads, and the requested pin
rides alongside it as a `requested_model` field on those same payloads (both are
`_redact()`-ed, since the pin is caller-supplied). The single-completion
meta (`subagent_completion_meta.single_completion_meta`, mirrored by
`website/src/lib/subagentCompletion.ts`) additionally carries `requestedModel`
and `resolvedModel`, plus the usage keys `credits` and `elapsed` (**Usage keys**
below). The frontend renders the resolved model as a chip beside the
agent pill and flags a **downgrade** — an amber chip plus a persistent
`role="status"` "Requested X, served Y" banner — when the two name different models,
on BOTH the completion card AND the **live** Subagents-panel row (`ActivityViewer`),
so a mis-pinned run is visible mid-flight, not only at completion. Because the pin
rides `subagent_done` (and its reconnect replay), a downgraded run that completes
before a reconnect rehydrates its card with the amber flag intact. For unpinned
spawns `requested_model="auto"` records the sentinel so the frontend shows a neutral
chip rather than hiding the column. "Same model" is decided by the shared
`normalizeModelKey`
(`website/src/lib/model.ts`, mirroring the backend `_normalize_model_key`): dotted vs
dashed spellings and case fold, and `auto`/`default` fold to "no pin", so an honored
pin whose wire spelling differs does not false-flag. Wave-digest completions
(`wave_chunk_meta`/`wave_final_meta`) carry no structured model field, but each
member's **served** model is surfaced inline in the digest body
(`ok_lines`/`fail_lines`) that both the parent LLM and the card already read —
`— \`id\` ✅ task · model <served>` — so batch members are auditable for which
model actually ran. Only the served id is shown (no requested/downgrade
qualifier): a raw requested-vs-resolved inequality is not the card's downgrade
fold and would false-amber every member of a normal `auto`-pinned wave, so the
amber-downgrade signal stays a single-completion concern until this shares the
card's fold (or the registry fold). The value is redacted through the
display context before it enters the broadcast digest text.

**Usage keys.** The single-completion meta carries the run's cumulative `credits`
(unrounded, as accounted, so retries and failed attempts are included) and
`elapsed` (seconds, unrounded): the values `format_subagent_usage` reads for the
prose line. A key is present only when its value is known: `credits` only when it
is a finite number above zero (zero also means the provider does not report
credits), `elapsed` only when it is a finite number of zero or more. A reader
treats an absent key as "not reported", not as zero. Beside them, flat, sit the
run's summed dollar cost `costUsd` (`SubagentInfo.cost_usd`, unrounded, under the
`credits` rule) and four token counts summed over the run's turns: `inputTokens`,
`outputTokens`, `cachedReadTokens` and `cachedWriteTokens`, each an integer added
only above zero. The accounting that sums credits and cost copies those sums to
`SubagentInfo` (`input_tokens`, `output_tokens`, `cache_read_tokens`,
`cache_creation_tokens`) as each attempt settles; they live on the in-memory
record only, like `cost_usd`. A harness that reports no tokens and bills in
credits (kiro-cli) adds none of the five keys. They are on the single-completion
meta only: the prose usage line, the wave digest and the card do not carry
them. Every wave-digest chunk
(`wave_chunk_meta`/`wave_final_meta`), mid-wave and final alike, carries `credits`
under the same rule: the sum for the members that chunk delivers, so a reader adds
up a wave's completion messages without counting a member twice. A digest chunk
flushes once its text reaches 60KB, but it never cuts a member line: the line that
trips the size trigger remains whole and may carry that chunk past 60KB. The
synthetic record of a forced flush is not a member and adds nothing. A digest
chunk carries no `elapsed` (parallel runs have no single elapsed total);
each member's time stays in its digest line. The keys cover completion messages,
not every billed run. The "result delivery failed" card and the restart-orphan
notice carry neither key. A completion that is skipped because the parent already
holds the result (returned inline by the blocking `spawn_sub_agents` tool, or read
in full through `spawn_status`) carries no figure. A wave chunk is skipped only
when every member it delivers was collected that way; a chunk that is delivered
includes its collected members in the sum.

## Completion Injection

Subagent results are routed back to the **originating session** via
`_subagent_done` in `slack/gateway_runtime/subagent_wiring.py`. The `parent_session_key` on `SubagentInfo`
tracks which session spawned the subagent.

**A silent run rings no completion bell on any route.** `SubagentInfo.silent`
gates the dashboard notification on every route that rings one — the tab-gone
route, the channel-parent fallback after exhausted injection attempts, and the
cron/no-parent route — and, under a cron, the channel post of the cron's reply
(`_deliver_cron_response`, which also reads the cron job's own flag). It
changes nothing else: delivery and injection are unchanged, the
injection-failure notice is an alert rather than a completion and stays, and an
undelivered report is still announced at the next gateway start. The flag is
set three ways, resolved once at admission (`messaging_api/spawn.py::
_parent_run_is_silent`): the SDK's transport-level `silent`, the call-level
`silent` on `spawn_run`/`spawn_sub_agents`, or inheritance — a spawn whose
parent is a silent cron job or a silent sub-agent is silent itself, so a
silent cron's whole spawn chain is quiet without each caller restating it, and
an explicit `silent=false` cannot opt back in under one. Admission-time
resolution means a cron flipped loud mid-run quiets only its NEWLY admitted
spawns; already-admitted children keep their resolved flag (the cron route's
live `or _cron_job_is_silent` read can silence in flight, never un-silence),
which errs toward quiet — the direction the decision chose. The resolved flag
is durable: the run's `state.json` row records `silent`, a continuation
inherits the original run's flag through the same `original`-else-row read as
`backend` and `depth` (`_continue_prelude_impl`), and the inheritance hop
falls back to that row when the live record is gone (a kept conversation's
first run after eviction, or any run after a gateway restart). Decision:
[2026-11-10-silent-subagent-completion-notifications](../../decisions/2026-11-10-silent-subagent-completion-notifications.md).
A guard-ratchet in `test/test_spawn_silent_flag.py` fails any new
`dashboard_state.notify` site in the injection routes that does not decide
`info.silent`.

The parent's tab is looked up first (`_parent_tab`, by the parent key the open slot
shows through `_slot_for_parent`, so a Task Runner result chat and a workflow
result tab are found by their published name, not the key folded); a tab restored
as a sidebar row loads its window off the loop before the completion lands. When
that lookup or load raises (an unreadable stored window), `_subagent_done`
logs it and treats the tab as closed: the completion takes the parent's own
route now, as a parked completion does, instead of escaping before any route
and waiting for the next start's re-announce.

The failure card (`_subagent_event` on `subagent_injection_failed`) and the
orphan notice (`_orphan_notify`) load a restored tab the same way and treat an
unreadable window as no tab too. The failure card then goes out as its
`subagent_injection_failed` frame only, and `_orphan_notify` returns `False`,
so the manager sends the notice to the owner instead. The failure card's tab and
`_orphan_notify` resolve the open tab showing the parent (`_displaying_slot`,
else the published tab name and the fold), so a Task Runner result chat and a
workflow result tab are found; `notify_injection_failed` names the tab through
the published tab name first for the same reason.

### Two-Level Timeout

| Timeout | Location | Duration | Scope |
|---|---|---|---|
| Outer cap | `subagent_parts/run_surface.py _run()` | 1200s (20 min) | Semaphore wait + injection combined |
| Inner cap | `slack/gateway_runtime/subagent_injection.py` (the channel and cron injections) | 900s (`INJECTION_TIMEOUT`, tunable via `KIROCREW_INJECTION_TIMEOUT`) | Single `stream_and_collect` call |

On timeout (inner or outer):
1. Kill stuck kiro-cli process via `sessions.reset()`; the outer cap leaves a parent whose own turn holds the session running (see `_ON_DONE_TIMEOUT` above)
2. Queue failure event into `slot._pending_subagent_failures`. This notice, and the one every other `notify_injection_failed` path queues, ends with the same warning and note lines the completion event carries (`delivery.completion_notes`), since `result.txt`, which it points at, holds none of them. A wave digest's notice also names every member the digest held, each by its own digest line, captured on its `SubagentDelivery` (`notice_line`) when the hold was taken: the result path, or for an incognito or temporary run its kept answer, a partial one named partial. A held member that stopped or failed rides too, marked `notice_only`: it keeps its own tombstone, so every settle skips it (`_settle_owed_reports`) and only the notice names it. The line is the copy, so a member whose record left `_agents` before the give-up (a dismissed card) loses nothing. An incognito or temporary run's own notice carries a partial answer too, named incomplete, since no file holds it. Those members get no `delivered` tombstone from the digest settle after a give-up (`_settle_digest_holds` skips it on `_report_undelivered`): the `subagent_injection_failed` handler notes them on the slot's ledger under the notice, so the drain that hands it to the parent settles them, and a restart before then leaves their folders to the next start's reconciliation (`test_wave_digest_give_up.py`)
3. Next `_run_chat` drains the queue into LLM context with `result_path`
4. LLM reads result from disk if needed

### Prompt-Busy Recovery

`_inject_with_retry()` in `slack/gateway_runtime/runtime_charge.py` makes up to 3 attempts (1 initial + 2 retries) of `stream_and_collect` on AcpError. Between retries: cancels orphaned prompt, exponential backoff. On `PromptBusyExhaustedError` or `AcpProcessDied`: resets the parent session only when `runtime_death.caused_by_this_session(client)` says the death was the parent's own runtime; on a shared runtime the parent is left to re-acquire on its next turn, so co-tenant sessions survive a death they did not cause. Either way the failure event is queued (`notify_injection_failed`). A backend that lost the parent's session is answered once by a reset and a fresh claim inside the same attempt. That claim is rebuilt from the ended session's `allocation_identity`, as the reset successor and the compaction restart are, so a thread on its own agent keeps that agent and the model it selects. The claim does not pass the approval policy, so the reloaded session's sub-agents start on the default policy; when the reset itself starts a successor for queued follow-ups, that successor's policy is kept whichever of the two registers first (`test_the_reload_rebuilds_the_parent_as_the_agent_and_model_the_reset_ended`). `SessionManager.reset()` re-raises a cancellation its end record absorbed at the metrics crumb hand-off (`record_session_ended`) once its cleanup has run, so a deadline that fires inside the reload still ends the attempt as a timeout and the reloaded prompt never runs without a deadline (`test_a_deadline_that_lands_inside_the_reload_still_ends_the_attempt`). Note: the 1200s outer cap (`_ON_DONE_TIMEOUT`) bounds total wall-clock time, so not all retries may fire if earlier attempts consume the budget.

**Person-only directives are refused out loud.** A completion's turn is not a person's, and no session applier reads its stream, so `_inject_with_retry` streams with `person_only_directive_refuser` (`dashboard/session_directive_apply.py`, the observer the cron turn and workflow steps use) on the parent's key: each completed `set_project`, `reset_conversation`, `chat_tag` or `suggest_followup` call is refused with `refuse_user_origin_directive` (its wording, and a SEL `denied` row), and the refusals of every attempt lead the reply the channel or cron route delivers. Nothing is applied. The reply itself loses each line that only quotes a directive marker (`session_directive.strip_quoted_markers`), which the model read in a tool result.

**The report turn is gated with the parent's session key.** Every attempt hands `stream_and_collect` the parent's session key, so the tool gate judges each call by the profile bound to the parent's surface (and the held limits of the Bot the parent session runs as), the identity the spawn gate gives that turn's spawns. A child that registers while a cron turn streams on its parent key records the agent that turn is judged as (`parent_agent`, from `cron_turn_agents`); its report turn hands the gate that name and notes it for its own spawns, so a `task` profile bound to it judges the turn in place of the surface profile, as on the cron turn. A child that waits in the queue until that turn has ended records the note held on the key when it is registered at its drain, usually none; a child that registers with no noted turn records none. A wave's flush-only record names the agent a held member of its wave recorded, so the turn that hands back those held reports is judged as theirs would be. A cron parent whose job shows in chat gets its report as a queued turn of the job's tab instead, except a run beside that chat (`cron_run_principal`); the queued completion carries the recorded agent, and the turn drained from it notes it for that turn's spawns until a person's words reach the card or the turn ([governance.md](governance.md)). With no profile bound there, the call is approved as before. It is marked unattended only under `hooks.fail_closed_unattended` ([governance.md](governance.md)).

**Reconnect recovery**: `subscribe_subagents` in `ws.py` restores both managed and native subagent cards. Managed subagents are authoritative in `SubagentManager` while the gateway that ran them is alive: running records replay as `subagent_snapshot`, and recently completed records replay as `subagent_done`, including terminal `elapsed` and cumulative `credits`. Managed results remain disk-backed and are not copied into inline Redux card payloads. The `agent` on those frames, on the live `subagent_done`, and in the crew log's `subagent/spawned` entry a restarted gateway folds the panel from (`admission/gate_reporting.py`) is `SubagentInfo.run_agent`: the spawn's own `agent`, else the execution record's `template_id`, the same name the `subagent_spawn` frame and the run's `state.json` carry, so a `crew=` or inherited spawn keeps its agent chip instead of the client's `kirocrew` default.

A replacement gateway process has neither, so the replay has a second, durable source for managed runs the live manager does not know, and that source is the CREW LOG: `ws.read_fold_subagent_records` folds each live slot's session for the `subagents` and `class` projections in one pass and maps the closed rows to `subagent_done` frames, which pass the same ownership filter, per-socket scope gate and `subagent_snapshot_batch` packaging as the live frames. That fold covers only the slots the socket views: the `slots` list a client sends with `subscribe_subagents` (the focused slot and split panes), slots it later names in a `subagent_replay` frame (the command center's sessions), and each slot a `slot_focused` frame announces; an app socket whose `subscribe_subagents` carries no `slots` list asks for the slots whose subagent cards it may see (`ws_event_scope.visible_subagent_slot_keys`, read at each subscribe), and an empty list asks for none. Each slot is replayed once per subscription, on one background task per socket (`dashboard/subagent_replay_scope.py`), so the receive loop never waits on a fold and a second request queues behind the first. The read itself runs on `subagent_replay_scope.replay_executor` (two `mc-replay` workers of its own), in a copy of the request's context, and never on the loop's default executor or `discovery_executor`: folds from many tabs queue among themselves instead of holding the workers `/api/health`, every other `asyncio.to_thread` caller and each chat turn need. A restarted gateway accepts sockets before its boot restore has put the slots back, so an owner socket that subscribes before `DashboardState.ready` (a tab reconnecting the moment the port answers) has that task wait for `startup_tabs_rebuilt` (the restore and, with channel surfacing on, the reconciler's first complete pass), at most `STARTUP_RESTORE_WAIT_SECS`, and admits the slots it asked for meanwhile only after it; past the bound a slot still not open is refused as before. A socket that subscribes once the dashboard is ready never waits, and neither does an app socket: its visible slots are read at subscribe. A unit whose bytes hold no `subagent/` entry is skipped before any fold; it is read whole once per process and after that only its appended bytes are read. The two folds of a unit that does hold one are cached by its segments' inode, size and mtime and shared by every socket. The log is the record, so a card's outcome, duration and cost are a fold of it rather than a store kept in step with it by hand -- which is also what lets the frames carry the per-child `credits` and `model` the folder reader never held. Live state wins whole: a row is admitted only for an id the live manager does not hold, and no fields are merged. Only a CLOSED row is replayed: a row with no outcome is a child still in flight that this process is not tracking, so a card drawn from it would wear a running pill nothing will ever advance, and the fold's own `running` count is what states those instead. Native cards are not in the session's log -- nothing on the native path emits `subagent/spawned` -- so they are still not recovered across a restart. A log the operator turned off (`KIROCREW_CREW_LOG` falsy) folds nothing, and the replay falls back to `subagent_persistence.read_panel_records` over the run folders on the same bounds and through the same gates: the opt-out is about the RECORD, not about the panel, so it costs the rebuild its per-child `credits` and `model` rather than the rebuild itself. That branch is also the only path on which the replay reads folders, which is what keeps exactly one dismissal record authoritative at a time.

`GET /api/spawn` keeps reading the run folders through `subagent_persistence.read_panel_records`, and that is not a second record of the same state. What the folders hold that the log does not is the run's own OUTPUT TEXT: `result.txt`, which that endpoint returns and the log deliberately never carries. The state facts stay off it -- outcome, timing and cost are read from the fold by the surface that draws them -- so the folder reader is a body store the endpoint consults for a body, not a parallel answer to "what happened to this child". A listing cut by the row cap or a saturated scan window is reported to the operator once per change for a NON-internal caller (the dashboard owner, an app token), keyed on `auditee` and kept on the handlers module: a WARNING when it becomes truncated or its scan window becomes saturated, one INFO `persisted spawn listing complete again` when it fits again, and DEBUG for every repeat in between, so the dashboard's 30-second poll does not repeat the WARNING. An internal caller's listing is scoped to its own session, so it is not remembered and warns on every truncated listing. The report is never in the payload or the SEL stream.

The rebuild is bounded by `PERSISTED_SUBAGENT_REPLAY_KEEP` (50 newest rows, capping the burst one connect delivers) and `PERSISTED_SUBAGENT_REPLAY_MAX_AGE_SECS` (one day, capping how far back it reaches). The age bound is separate from the native terminal TTL because it answers after the process is replaced, which is routinely more than an hour later. Both are measured on each row's `started_ms`, the `subagent/spawned` entry's own envelope stamp, which is also what orders the cap newest-first -- `seq_spawned` orders rows inside one log and says nothing across two, so a cap applied over several sessions needs the stamp. What actually survives to be replayed is decided by the log's own retention plus the fold's `OPEN_RETAIN_LIMIT`, not by this bound: a session that dispatched past the cap keeps its totals exact and reports the shortfall as `omitted`, which the panel section draws. A row with NO outcome is not given one: it is skipped until a closer lands, because a card claiming `completed` would contradict the orphan notice injected for that same run; a row whose closer recorded an outcome outside the three a card can draw becomes `failed` with the orphan wording, which is the same answer `classify_persisted_ending` gave an unreadable ending, and never `done` -- the client's terminal precedence falls through to success for a value it does not recognise. What the row cap cut is COUNTED and returned with the rows, and the consumer says it once per rebuild as a WARNING naming the cap and the count, because a truncated tail otherwise reads exactly like a population that never held those runs. The fold read also tallies the cut per slot, each cut record under its OWN slot (the one never pushed, or the one the newer record displaced), so the per-slot counts sum to the WARNING's total and a slot holding fewer runs than the cap is still cut when the shared cap says so. That per-slot count is ALSO sent to a dashboard socket, because the sub-agent chip acts on it: after the batch's frames, and only while the replay is still wanted, one `subagent_replay_truncated {slots: {<slot>: {n, at_least}}}` frame names each slot with `n > 0` or `at_least`, through the same redaction path as the replay frames. Before it is sent each slot is checked again ON THE LOOP: a slot that is no longer open, or whose owning app is not the one the pre-cap snapshot read, is left out, the same race the per-record gate handles. An app socket never receives it, and no `ws_event_scope` table names it. The count is exact over the rows the folds hold. A unit past the fold's own `OPEN_RETAIN_LIMIT` (its drawn plus dismissed rows reach the limit and it has `omitted` dispatches) keeps its FIRST dispatches, so its newest runs are neither replayed nor counted: the unit-rows cache carries that as a per-unit flag, set only when the unit also has a closer that matched no row (`totals.closed_unmatched`, which a cut dispatch that finished always leaves; a capped unit with no such closer is not a floor), cached with the rows, and such a unit makes its slot `at_least` only once one of its rows has passed the age window and the caller's own bounds -- the dispatches it cut are newer than that row and share its slot and owner, so they fall inside both too -- which the chip states without a number and without calling the runs older. The WARNING stays the operator's report: a truncation refuses nobody, so it is not a permission decision and is kept out of the SEL deny stream, which carries the ownership and scope refusals an operator reads that stream to find. With the crew log switched off the folder scan sends no frame, and the WARNING is the only report. "Dismiss done" clears the slot's note on the client and dismisses the cards it held in the log; the older runs it did not dismiss come back as cards on the next reload, which states its own cut, if any. The count is computed over the CALLER'S OWN admissible set, because the caller's visibility filter runs before the cap: filtering afterwards would let a record the caller may not see occupy a slot its own runs need, and would make the number disclose how many foreign runs exist.

Ownership of a replayed record is decided by `ws_event_scope.persisted_replay_denial_reason`, not by the per-frame scope gate alone. It answers `""` for an admitted record, `"slot_missing"` when the slot is absent or still under construction, and `"persisted_owner_mismatch"` when the run's recorded app differs from the slot's present owner, so a slot that has not hydrated yet is not recorded as an ownership breach. `_subagent_visible` admits on the slot's **current** `_app`, which is the right question for a live run and the wrong one for a record read back off disk: slot keys are caller-supplied and are not namespaced by app, so the key an app's run was recorded under can later be created by a different app, and the gate would then hand the old run to the new owner. The predicate therefore requires the run's own recorded app to equal the slot's present owner and fails closed both ways, so a run no app owns matches only a slot no app owns. On the folded path that recorded app is the `class` fold's `app`, which holds the FIRST owner the session ever had and never moves off it -- a log that was an app's stays an app's, which is exactly the property the equality needs, and it is read from the same one-pass fold the rows come from. Any future change to slot-key allocation has to preserve that equality. The predicate is evaluated ON THE EVENT LOOP, twice, and never from the worker thread. Once before the off-loop scan, as `ws_event_scope.persisted_precap_readings` (which pairs `slot_owner_snapshot` with `visible_subagent_slot_keys`) fed to `persisted_precap_denial_reason`, whose answer sizes the row cap over the records this caller may see; and once again on each surviving record with `persisted_replay_denial_reason` before its frame is kept, which is the authoritative decision. A slot's owner can be reclaimed while the scan runs, so a decision taken inside the worker thread would be read from state the caller no longer describes. Both halves answer the SAME reason shape, because they are two halves of one decision and withholding a record IS the permission decision: a bool on the snapshot half would force a caller to drop a record with no record of why, which is the normal case, since the two apply the same equality and most refusals never reach the loop half. The two sets are disjoint, so nothing is audited twice. Each refusal emits a SEL event through the same `_audit_deny` chokepoint the per-frame gate uses, under its own reason so an ownership refusal and a scope refusal are not read for one another; and an ADMISSION emits `_audit_allow`, because a stream carrying only refusals can show what was blocked and never what was released. `GET /api/spawn` shares the loop-taken ownership half and the same audit chokepoint, but NOT the pre-cap pair: it consults `persisted_snapshot_denial_reason`, which answers on ownership alone, where the replay's `persisted_precap_denial_reason` adds the visibility half (`persisted_not_visible`). The replay needs that half because a socket subscribes to declared event types; the REST caller declares none, so there is no declaration for a record to fall outside of.

The pre-cap decision carries TWO independent bounds, ownership and VISIBILITY, and both are needed before the cap: a record may name a slot the caller owns while carrying an event the caller never declared, and may be visible under a declaration while belonging to another app. Sizing the cap on ownership alone lets a burst of records this client cannot see spend the slots its own visible runs need, and the cut count is then computed over records that were never its to receive. Visibility is reported first because it is the broader refusal — a declaration gap must not enter the stream as a cross-app breach. Using it before the cap is safe despite the answer being time-varying, because of which way it moves: `app_events_revoked` reports NOT revoked on a cold cache and schedules the refresh, so the cold answer is the OPEN one and warming can only narrow it, and pre-cap open then post-cap closed costs a cap slot the authoritative gate reclaims. The losing direction needs an app re-enabled mid-scan, which costs one run one replay that the next reconnect carries.

A terminal outcome, once recorded on disk, is not erased by a later tombstone write that carries none. `write_tombstone` REPLACES the file and only its `**extra` can supply `outcome`, so a caller with no opinion about the outcome — a delivery acknowledgement is the ordinary one — would otherwise drop what an earlier write recorded, and `classify_persisted_ending` would fall back to deriving an outcome from `cause`, where `delivered` derives `completed`. A user stop reaped and then acknowledged would read as a success. The carry-forward lives at the single write rather than in each call site's argument list.

`died` is carried on the same grounds and through the same read, with one difference: every write stamps it, so the carry is what keeps the field meaning the run's ENDING rather than the moment of the most recent bookkeeping write. The read is taken on exactly ONE condition, `outcome` absent, and that condition is load-bearing rather than incidental: a caller supplying an outcome is recording an ending, so its own fresh stamp IS that ending and there is nothing to carry, while widening the condition to "`died` absent" would take the read on every such caller — including the sync writers reached from a coroutine, where this function's synchronous file I/O must not land. A panel card's duration is the run's, and a delivery acknowledgement lands whenever the parent got round to the result. Where no write happened at the ending at all the carry has nothing to preserve — the queued and digest-held paths skip `mark_delivered` at completion (`_defer_queued_delivery`, settled later by the drain), so the acknowledgement is their FIRST tombstone and its stamp is the delivery wait. The run's own `result.txt` is the completion evidence that survives there: the run appends it as its output streams, and its ending writes it last: a claimed completed ending rewrites it whole from memory after post-processing (or removes it, for an answer with no text), and any other ending caps it in place from `_run`'s `finally`, while delivery and retention only read or remove it. `_panel_record` reports the `elapsed` the tombstone records, the value `spawn_status` reads back: every ending of a run that started writes the run's own terminal `elapsed`, and a later write that supplies none (a delivery acknowledgement, or a restart that records no outcome replacing an ending the shutdown drain cleared) carries it and `credits` forward with `died`, but only from a tombstone whose `started` is the run's, because a row claimed again is a new run and the panel likewise ignores a recorded `elapsed` from another `started`. Only for a tombstone that records none (a refusal, a queued stop, a restart with no ending to carry), or while a completed run has no tombstone yet, does it derive the span, to the EARLIER of the tombstone's `died` (the state's `updated_at` while there is no tombstone) and that file's last write, and a run with no file -- no output, or a whole answer with no text, even when an earlier attempt streamed some -- falls back to that stamp. The file time is not the ending of a timeout, failure or stop: the in-place cap writes only a file over the cap, so below it the last write is the last streamed chunk. Only the duration uses it. The record's own retention window stays on the latest timestamp, because a run whose result reached its parent moments ago belongs in the panel whenever it happens to have finished. `_panel_record` reads `tombstone.json` once and hands that reading to `classify_persisted_ending`, so a record's `died`, retention window and outcome come from one version of the file and a poll opens it once per run folder. It hands over the `state.json` it read as well: a completed run whose answer is not delivered yet has recorded its ending only there.

That carry-forward adds a disk READ to a function that already wrote, so it sharpens an obligation the write already carried: `write_tombstone` is synchronous and must not run on the gateway's event loop. The invariant is REACHABILITY, not enclosure — a sync helper called from a coroutine still runs on the loop — so every path that takes this disk READ crosses an offload. Five of them do so explicitly: `mark_delivered` on the delivery path and on a leaked process's acknowledged delivery, the two `gateway_restart` writes in orphan reconciliation and orphan notification, and the digest-hold settlement, which is itself a coroutine for this reason and whose re-entry guard still holds because the id swap precedes every await. The settlement carries a SECOND obligation the others do not, and it follows from that same swap: the held deliveries are detached from `info` irrevocably, so the batch is handed to ONE `settle_delivered_batch` worker operation rather than awaited per delivery. A per-delivery await makes every one after the first a cancellation point, `CancelledError` is not an `Exception` and so escapes the per-delivery guard, and nothing re-arms the deliveries already taken off `info` — each one then keeps no `delivered` tombstone, which is the marker restart reconciliation uses to EXCLUDE a folder, so it replays as a duplicate completion. Handed over whole, the worker finishes the batch whether or not its waiter is still waiting. The batch takes the `SubagentDelivery` records rather than bare ids because the tombstone carries the run's terminal usage: settling by id alone would write a `delivered` tombstone with no `elapsed` or `credits`, so a held wave member would show no usage in the panel while its siblings carry theirs. That batch writes through the `mark_delivered` the MANAGER resolved, passed in as `writer`: the manager's modules take their names from the facade, the facade is the single point anything substituting the write replaces, and a batch reaching past it would be the one delivery path ignoring the substitution. The drained queue offloads with its own `await asyncio.to_thread(mark_delivered, agent_id, elapsed=…, credits=…)`, the same pattern; it stays per delivery because its deliveries come from its caller rather than from detached state, and because each one must first await its own teardown gate on the loop. Note the namespace: a manager method whose name ends in `_impl` executes with the FACADE's globals, so inside one the module's own private alias is not defined and the offload must name `asyncio`. The remaining `write_tombstone` callers pass an explicit `outcome` and take no carry-forward read: they are a run's ENDINGS (`SubagentManager._write_tombstone`, reached from `subagent_manager/run_lifecycle.py`, `run_turn.py`, `cancellation.py` and `terminal.py`), and they cross an offload too. `_write_tombstone` reads the record's fields on the caller's thread, so the tombstone carries the run as it stood when its ending was recorded, and hands the disk half (the state read for the recovery action, then the fsynced write) to a worker thread through `queue_record_write`; with no running loop it writes inline. An ending in a coroutine calls `await self._manager._write_tombstone_off_loop(info, cause)`, which queues the write and waits for it (`_tombstone_landed`) before the ending goes on, so the teardown that follows reads a record that is on disk. A reap (`_reap_once_impl`) is the one ending that queues without waiting: its slot release, queue drain and row settle stay in the loop step that records the ending, which is what keeps a stop of many runs to one burst of queue-depth frames. The READER waits instead. `_report_terminal` publishes `subagent_done` and the queue depth from the in-memory record and then waits for the run's newest record write (`SubagentInfo._record_writer`) before it tries the parent's injection, so "written before delivery is attempted" holds for every ending, a reap's included, `mark_delivered` follows the ending's tombstone, and the reap that awaits its report returns with the record on disk. A caller that only JOINED a reap in flight is released when the report is, a moment ahead of that write. `_teardown_run_session` waits before its `read_tombstone`. Each wait is drained like every other off-loop write of the run and bounded by `_STATE_DRAIN_TIMEOUT` even uncancelled, like the ending's result write: past it the worker finishes detached under the conversation hold (`_abandoned_state_writers`) and the caller goes on, so a wedged disk costs one run that bound and freezes no chat. A cancel that lands during the wait is drained and absorbed, as in `_cap_unclaimed_result`: the run is recording its ending, and the cost row, the slot release and the report that follow the write in every caller must still run. The report's own wait (`_await_record_writer`) differs in one way: it re-raises a cancel once the write is drained, because a report the shutdown cancels there must end cancelled, which is how `cancel_all` tells an undelivered report from a delivered one. **A tombstone that lands after its report was abandoned clears itself.** `cancel_all` re-admits an undelivered run to orphan recovery by clearing its tombstone, and a write that outlasted every bounded wait may not be on disk yet when it does. So `cancel_all` first sets `SubagentInfo._report_abandoned` and then clears, and the worker reads that mark after it publishes and clears its own file (`clear_tombstone`, the same rename, so the ending is still carried into the tombstone reconciliation writes). Either the clear found the file or the worker's read sees the mark, in every interleaving, with no wait added to the shutdown; a tombstone left there would hide the folder from `list_orphans` and the completion would never be recovered. `test_subagent_record_writes_off_loop` holds all of it: a slow write does not block a concurrent request, the report waits for a queued tombstone and ends cancelled when cancelled there, a late tombstone leaves the folder to `list_orphans`, and an AST gate fails a `_write_tombstone` call in a coroutine that neither waits (`_tombstone_landed`) nor is the reap.

**One record writer per run, in order.** `queue_record_write` (`subagent_parts/run_record.py`) starts a run's record write only once the run's earlier one (`SubagentInfo._record_writer`) has landed. The spawn's `state.json` is therefore on disk before the run's first tombstone starts — a stop or a reap that lands while the spawn's write is on the disk queues behind it — and two tombstones of one run land in the order they were asked for, so the later one replaces the file (the run's own arm, then the reap's re-write under the same cause with `leaked_process`). Which ending is recorded is decided on the loop, by the first-arrival `done` guard, before any write is queued. Two runs do not share a queue and write in parallel. **A delivery's tombstone goes through the same queue.** An ending's tombstone can outlast every bounded wait on it and still be on its worker thread when the parent takes the completion. Written straight to a thread, the `delivered` tombstone would land first and the ending's would then replace it, dropping `delivered` and, for a run whose kill failed, the `leaked_process` flag the next start's `list_leaked_processes` reads. So the report's two `mark_delivered` writes, the digest-hold settle and the drained queue's settle are written with `_write_record_in_order` (`queue_records_write`): the write starts once the earlier record write of each run it names has landed, however late, and it is awaited like `asyncio.to_thread` (a cancelled waiter leaves it to finish, so the digest settle is still one worker that completes the whole batch). A member whose record has left `_agents` has no live writer and is written directly, as are the `gateway_restart` writes and a restart orphan's carried record.

`GET /api/spawn` bounds an app caller by its app claim UNCONDITIONALLY, so the reused-slot-key exposure is closed for an app whatever its session scope resolved to: a run recorded by another app fails `persisted_app_mismatch` and never reaches the session or ownership checks. The SESSION bound is the conditional one, on `internal_auth` — the same condition the live branch applies to the same field, so the durable half of one listing is neither wider nor narrower than the live half beside it. It is deliberately not conditional on the resolved memory store, which answers empty for a verified internal caller on the default store exactly as it does for the dashboard owner and would therefore lift the bound for nearly every attested caller it exists to bind. The uncovered case is the DASHBOARD OWNER, deliberately: a record's app is whatever spawned the run, which need not match the app of the tab now reading it, so narrowing the owner here would empty the panel on exactly the cold start the durable listing exists to serve.

The REST listing's app bound gates on the presence of the caller's app CLAIM, never on a transport flag. `derive_caller_app` states that app-ownership checks read `request["app"]`, and publication is narrowing-only: every arm sets the claim only for a positively resolved app and leaves it absent for the dashboard user, which is the same fact the middleware inverts into `is_dashboard_user`. A flag answers which credential arrived, and four arms publish an app claim while only the internal-secret arm sets `internal_auth`, so a bound keyed to that flag is absent on exactly the cookie and token transports an installed app normally arrives over.

**Dismissal**: because a durable reader answers from something that outlives the process, dropping a run from the manager is only half of a dismissal: `settle_before_delete` pops the run and leaves the durable trace, so on its own the dismissal would last only as long as the process and the next rebuild would send the card again. The PANEL's half of a dismissal is therefore an entry in the owning session's crew log, `subagent/dismissed`, written by the dismiss route: the panel's durable half is a fold of that log, the `subagents` fold adds the type to `affects` and marks the row dismissed, and its render stops offering the row while leaving every total where it was. Keeping it anywhere else is a second record of a fact about the session. `subagent_persistence.record_panel_dismissal` is such a registry, keyed on the run's FOLDER at both ends: the write refuses without one, and `prune_orphan_panel_dismissals` drops a record whose folder has gone. A `delivered` folder is reclaimed within the hour while the log keeps the child for the replay's whole day-long window, so a dismissal held only there would let the card come back. The owning session is resolved cheapest-first, from the emitter's own in-process spawn pin and then from the live slots' logs, because the case that matters has neither a manager entry nor a pin: both died with the gateway that wrote them. That registry stays, because `GET /api/spawn` reads the folders and `read_panel_records` skips a recorded id there. A dismissal the registry holds and the log does not is corrected INTO the log rather than read around: on each panel replay `ws.backfill_legacy_panel_dismissals` appends the missing `subagent/dismissed` for a child the registry marks dismissed and the log does not, and excludes the ids it corrected from that same read, because the append is queued and the fold that follows may not carry it yet. It is idempotent through the fold's own behaviour: the render stops offering a dismissed row, so a corrected child is not among the rows a later pass walks, and the registry is read at most once per child and never written from that path. The record is written at the pop rather than in the route, so the two halves cannot come apart, and `DELETE /api/spawn/{id}` writes it directly for an id that exists only on disk — which after a restart is every finished run. The route answers 404 only when NEITHER record can be written, since a log that records the child is enough to keep the card gone whether or not a folder survives. Each crew-log append is WAITED on until it commits, bounded, because the queue returns as soon as the entry is handed over and once the folder is reclaimed that entry is the only record of the dismissal -- publishing on the handover reports a dismissal the next reconnect undoes, with nothing left to explain it and nothing for a retry to act on. A half that was owed and did not land answers the retryable 503 whichever half it was. That arm is the dashboard owner's alone, exactly as wide as what the owner can already see, since an app token holding a reach over runs it cannot list would be a new capability; an absent app claim is refused rather than trusted, and an id with no folder keeps its 404 only when no unit holds it either, because then nothing durable can rebuild that card. A run a unit DOES hold is not an unknown id: if its append does not commit the route answers the retryable 503, not 404. Both arms are audited under `spawn.dismiss`.

The record lives in its own top-level `panel-dismissals/` leaf of the data home, OUTSIDE the run folder, and deliberately NOT under `trust/`. A dismissal is an OWNER decision about what the panel hides, which makes it the same class of record as `crew-panels`, `crew-teams` and `tag-grants` — and each of those is its own top-level leaf precisely because `trust/` is a declared sandbox READ-WRITE exception (in-sandbox `verify_session_pid` reads `trust/sel_hmac.key` and the in-sandbox MCP servers append to the audit log). A record under `trust/` stays writable by a sandboxed command that builds the path at runtime, which command matching cannot catch because it has no literal path to match; the cleanup identities that live there are not a precedent for adding records to it. So the leaf is registered in four places, and because nothing in the code fails when one is missing, each is pinned by name in `TestTheDismissalStoreIsRegisteredEverywhereItMustBe`: `paths._CREW_SECRET_LEAVES` for the file gate, `sandbox._CREW_HIDDEN_LEAVES` for the bind mask, `_CREW_PRECREATE_HIDDEN_DIR_LEAVES` because the directory is created on the first dismissal and the mask loop SKIPS a name that does not exist, and `_CREW_NO_ALIAS_LEAVES` because a symlink would attach the mask to the target and leave the name writable. `state.json` and `tombstone.json`, by contrast, are agent-writable, so a marker kept in there would let a run hide its own card from every later rebuild. The write goes through `atomic_write(..., restrict_to_owner=True)` so the lockdown lands on the temp file before the payload and before the rename. The run FOLDER is deliberately left in place rather than deleted — `spawn_continue` reseeds its session map from that folder's `state.json`, so removing it to hide a card would also destroy a conversation the user can still continue, and would take the result text and the prune bookkeeping with it. The reader fails OPEN: an unreadable record yields no id, so a filesystem fault resurrects a dismissed card, which the user can dismiss again, rather than hiding a run nobody dismissed. Records are reclaimed with their folder at both removal sites (`delete_agent_folder` and `prune_stale_tombstones`), and `prune_orphan_panel_dismissals` sweeps once per prune cycle for a folder that left by some other route.

Native subagents (kiro-cli's, KAS's, Claude Code's Agent tool on the claude backend, and Codex's native subagents on the codex harness) run inside the parent ACP turn and are owned by the parent dashboard slot. `DashboardState.native_subagent_snapshots()` replays running native cards as `subagent_snapshot` and recent terminal cards as `subagent_done`. A native `subagent_done` payload may include optional `task`, `agent`, and `result` fields, and a KAS engine sub-agent's frames carry `engine: true` and `engine_turn` (above, *What the dashboard shows for a KAS engine sub-agent*). `result` is a redacted output tail bounded to 8,000 characters, with an explicit truncation marker when earlier output was dropped. Running output retained for replay is bounded to 40,000 characters, with an 80,000-character hard accumulation ceiling. Terminal native records are retained globally up to 50 cards for at most one hour. `DELETE /api/spawn/native:<id>` stops a running card, which is still in `_native_cards`; every completion path unregisters a card from there, so a finished one is dismissed instead: `DashboardState.dismiss_native_subagent` marks its slot's terminal record `dismissed`, the replay skips it, the dismissal is audited under `spawn.dismiss`, and the answer is `{"ok": true, "cancelled": false, "dismissed": true}`. Like the persisted-run dismissal, it refuses an app token, or a request with no app claim, with `403 app_token_forbidden`. The record is marked rather than removed because while the parent turn runs the tracker is the roster reconciler's own dict, and a removed session id that a later `list_update` still lists would be drawn as a new card. An id no slot holds as a finished card answers 404, and a native card from an earlier turn is one: the next turn's start drops that turn's records. Nothing can draw such a card again, so the Subagents panel's "Dismiss done" treats a 404 as already cleared and shows its warning only for any other refusal, such as the `503 dismissal_unwritable` of a persisted run whose dismissal did not land. The client treats `done`, `error` and `stopped` as monotonic terminal states, so a stale running snapshot interleaved after a live completion or stop cannot demote the card. The one exception is a `stopped` card that approval reconciliation retired because no process was found: a snapshot naming that run proves it launched, so it may revive the card.

Claude Code's Workflow agents are native subagents too; a Workflow agent's card outlives the turn while its run lasts (below, under *MCP Tool: `spawn_sub_agents`*).

**Stop on a native card**: the card's Stop sends `DELETE /api/spawn/native:<id>`, which asks the slot's running turn's client whether its harness can stop that one child (`dashboard/native_child_stop.py`). On a backend in `ACP_BACKENDS_NATIVE_CHILD_CANCEL` (claude), a running Agent-tool child whose `subagent_update` granted `capabilities.cancel` is sent `session/cancel` naming the child, never the parent (`AcpClient.cancel_native_child`); the route answers `{"ok": true, "cancelled": true, "stopping": true}` and leaves the card open until the adapter's `idle`/`cancelled` report closes it as `stopped` (the tracker record's `stop_requested` mark; a `cancelled` end no Stop asked for stays failed). The child's open permission requests and questions are settled as the chat's Stop settles its own, a permission for that call alone. A card the child's own end closed meanwhile is left as drawn. Otherwise (kiro-cli and KAS children, a Workflow agent's `native:<task_id>:<agent>` card, a child granted no cancel or already ended, a slot with no running turn) the route closes the card alone as `stopped` and the child runs on inside its parent. Both are audited as `cancel_native_subagent` / `cancelled_by_user`, the harness stop with `harness_cancel: true`. See claude-code-provider, *Native subagents*.

**Redaction**: All subagent event payloads (running snapshots and done events) have the `agent` field redacted before sending to the dashboard. Task text is redacted before truncation to prevent credential patterns spanning the boundary.

| Parent Session | Backend Delivery | Client Follow-up | User Sees |
|---|---|---|---|
| Dashboard (`dashboard:*`) | Append as user message + broadcast via WS | TUI/web re-injects via `sendMessage` → LLM round-trip | LLM's response summarizing the result |
| Slack (`slack:*`, a parent with a mapped Slack thread, or a legacy bare-ts key) | Inject into the parent ACP session (`_inject_with_retry`, up to `_MAX_INJECT_ATTEMPTS`), then post the synthesized reply into that Slack thread, in the session's stored channel or else the owner DM + dashboard notification | _(none)_ | LLM's synthesized reply in the Slack thread |
| Non-Slack channel (`telegram:*`, `discord:*`, `unified:*`, …) | Inject into the parent ACP session, then send the synthesized reply through the governed cross-surface transport ladder (`_deliver_channel_reply` → `_resolve_channel_target` → `MessagingTransport.send_markdown`, since the reply is the agent's markdown) + dashboard notification. Target resolution: origin link (recorded by Discord's inbound dispatch) → non-Slack mirror link (e.g. Telegram `/link`) → for **direct (1:1) sessions only**, the stored `"{namespace}:{user_id}"` channel value, resolved to a postable conversation via `transport.resolve_configured_target`. Group/forum sessions without an origin/mirror link, channels whose dispatcher records neither, and denied/unsupported egress all degrade to notification-only — never a cross-conversation send. | _(none)_ | LLM's synthesized reply in the channel conversation |
| Other machine parent with no channel namespace or Slack thread (e.g. `taskrunner:*`) | Inject into the parent ACP session; no channel post | _(none)_ | Nothing in any channel |
| Cron/no parent | Dashboard notification only | _(none)_ | Notification panel entry |

### Post-fan-out Synthesis Turn

After a fan-out of sub-agents, a single dedicated **synthesis turn** produces
the user-facing summary (restate goal → synthesize across all results →
recommend next actions), instead of leaving the last visible message as a
per-sub-agent completion note. Dashboard chat only.

- **Arm** — in `_subagent_done`, IN MEMORY ONLY and with no await, cheapest
  check first: not a flush-only record, not an id the blocking tool collected
  inline, `running_agents_for(parent_key) == []`, and no
  `has_in_memory_pending_work_for(parent_key, exclude_id=info.id)` (a spawn in
  the dispatch window, another child whose report still waits on its teardown,
  a live follow-up watcher) — then set `slot._pending_synthesis = True` and add
  the child's id to `slot._synthesis_armers`. An already-armed slot still adds
  the id; an arm on an unarmed slot clears the set first, so ids from a
  synthesis that already ran or was dropped do not count. An inline-collected
  skip (`_skip_inline_collected`) removes only its own id and disarms when the
  set is then empty, so a wave member the blocking tool returned cannot cancel
  a synthesis a background child armed. The arm
  sits on the delivery path, so it never waits on the task store's writer, and
  with no await the tab cannot close nor a sibling register under it. A child
  only the store holds is the fire gate's to see. A probe that raises leaves
  the synthesis disarmed.
- **Fire** — `chat_turn.queue_cycle._finish_queue_cycle` asks the ONE store-reading
  check, `chat_utils.synthesis_fire_verdict`, on the slot's real session key
  (`effective_session_key`, which a channel- or cron-born tab does not spell
  `dashboard:<slot>`). It holds for a running child or an in-flight delivery,
  for the same in-memory terms, and for a child only the store holds
  (gate-deferred, waiting for a slot, or claimed and not registered), and
  answers `unknown` for a store nobody could read. Only `clear` launches the one
  tracked synthesis task; `_run_pending_synthesis` reuses that verdict and reads
  no probe of its own. On `unknown` the idle slot re-checks on a timer
  (`_SYNTHESIS_RECHECK_SECS`, at most `_SYNTHESIS_RECHECK_MAX` times, one timer
  per slot, cancelled by `begin_close`), because no completion is left to
  re-trigger it; a real "attached" answer waits for that child's completion.
  When synthesis does not fire, a user message queued while the gate read the
  store is drained as at a normal turn end (`_start_next_queued_turn`, which
  keeps its own `hold_users` rule). `_synthesis_inflight` prevents duplicates.
  After a person's Stop the fire site, its re-check and a synthesis task already
  launched leave the arm in place until the tab's next turn (*Dashboard Stop and
  subagent UI*).
  There is **no readiness wait**:
  readiness is latched at gateway boot and refreshed only on explicit user action,
  so parking the arm on it would strand the synthesis indefinitely. The task
  clears the arm once the delivery guards pass, immediately before starting one
  timeout-bounded `_run_chat` turn with `SUBAGENT_SYNTHESIS_PROMPT`; a signed-out
  CLI surfaces as an `AcpAuthRequired` error card from that turn.
- **One-turn batch** — the gateway counts each completion it queues or launches
  into the slot (`slot._synthesis_completion_turns`; a wave digest is one). When
  the turn-end fire gate (`_finish_queue_cycle`) answers `clear` and the count
  is exactly 1, that one turn already reported the whole batch:
  `_drop_single_turn_synthesis` consumes the arm and the cycle ends as an
  ordinary one. A count of 2 or more is dropped the same way when the turn that
  took the batch's last result ended successfully on reply text after its last tool call:
  the completion that arms the synthesis carries `SUBAGENT_FINAL_COMPLETION_NOTE` at the end of its
  announce. The arm reads in-memory state only (a sibling queued in the task
  store is not counted), so the note is conditional: this may be the batch's
  last result, and the model writes the consolidated report in that reply if no
  other sub-agent of the batch is still queued or running. The drop itself is
  store-safe, because it is evaluated only after `synthesis_fire_verdict`
  answers `clear`; a store-queued sibling holds the synthesis. Every turn end
  (`_turn_record_outcome`) records in `slot._synthesis_final_turn_ran` whether the newest turn took that note,
  landed, ended with a successful stop (`turn._stop_class.is_success`: `end_turn`
  or an absent stop reason), and wrote reply text after its last tool call
  (`turn.assistant_text`, which every tool boundary flushes and resets).
  A quiet end (`nothing_to_do`), a failed or refused turn, or a turn whose only
  text is narration before a tool call
  leaves it false, so the synthesis fires. A count of 0 fires, and so does the outage
  re-check: it runs only after an `unknown` verdict, so the occasional extra
  synthesis it allows is one main already ran. The count and the flag reset
  when the synthesis runs or is dropped, and when a user message drained at a turn's end
  disarms an armed synthesis after the fire gate answered `clear`: the turn-end
  hand-off (`_hand_off_queue`) reads `synthesis_fire_verdict` while the ending
  turn still holds `slot.task`, so no turn can start during the read, and
  passes the verdict to the drain as `end_batch`. The drain itself
  (`_start_next_queued_turn`) reads no store and keeps origin/main's await-free
  dequeue; every other drain (Run now, Continue, rewind, regenerate, the parked
  drain) keeps the count. A `held` or `unknown` answer, as for a user message
  drained while a child is still out, leaves the count alone, so that batch
  keeps its synthesis.
- **Claims, not proof** — the synthesis turn only runs for a batch whose
  results spanned turns, so the note for a run that cannot have done on-disk
  work rides on the result itself, in every delivery shape. A completed run that
  made no tool call (`SubagentInfo.made_no_tool_calls`: no `tool_call` frame and
  no permission request, the `tool_count`/`turns` pair the replay gates already
  read as "no side effect happened") wrote no file,
  ran no command and made no commit, yet it can still narrate one -- the usual
  shape for a reasoning-only agent (`"tools": []`, such as `kirocrew-lite` or
  `kirocrew-knowledge`) handed write work. Its lone `[Subagent completion
  event]` ends with one ``⚠ Agent `<id>` made no tool calls in this run…`` line,
  a wave digest carries the same line under that member's entry, and
  `spawn_sub_agents` adds an `unverified` field to its completed record
  (`constants.NO_TOOL_CALLS_NOTE`; `GET /api/spawn/{id}` reports
  `made_no_tool_calls` for a completed live run, and a status read without it
  attaches nothing). `spawn_status` on a completed run puts the same
  `This agent …` line (and the `LEAKED_TOOL_CALL_NOTE` one for
  `leaked_tool_call`) ahead of the result when the flag is exactly `true`, in
  paged and grepped reads too, so a later re-read keeps the warning. The
  note asks the parent to check reported changes on disk; it does not tell it to
  redo them. A failed or stopped run gets no note, since its own text already
  says the output is not a finished result. The dispatch is never refused and
  its reply carries no note: whether a task needs writes is not decidable from
  its prose, and the narration arrives in the completion, not the dispatch.
- **A watchdog-ended turn** retains `end_turn` and the completed outcome for
  compatibility. The completion's `stale_idle_secs` is carried on `SubagentInfo`;
  `stale_turn_end_note` formats `run_record.STALE_TURN_END_NOTE`.
  The lone completion and each wave member warn how many seconds the run stopped
  producing output, that the watchdog ended the turn, and that unfinished files
  or steps require artifact verification. `GET /api/spawn/{id}` carries the note
  as `stale_turn_end`; `spawn_sub_agents` and `spawn_status` preserve it outside
  the result's truncation. The run records `stale_idle_secs` in `state.json`
  in the same write as `result_complete`, so after a gateway restart the
  rebuilt completion notice and `GET /api/spawn/{id}` carry the same warning.
  Other completions carry no such warning. No retry is
  started, since earlier tool calls may already have taken effect.
- **A leaked final tool call** — a run can end on a normal `end_turn` with its
  last tool call written into its text instead of run. The run reads the text
  streamed after its last tool call (a `tool_call` frame or the run's own
  permission request; a child escalation is not one) -- its final segment -- with the
  dashboard's own `has_leaked_tool_call` (quoted code is ignored) and records
  `SubagentInfo.leaked_tool_call`, carried on `subagent_done`. The note rides
  where the no-tool-calls note does: one ``⚠ Agent `<id>` ended with a tool call
  written as text…`` line on the lone completion event and under the member's
  digest entry, a `leaked_tool_call` field on the `spawn_sub_agents` record, and
  `leaked_tool_call` on `GET /api/spawn/{id}` for a completed run
  (`constants.LEAKED_TOOL_CALL_NOTE`). Notice-only, like the dashboard's
  mixed-turn leak notice (`should_notice_mixed_turn_leak`): earlier calls may
  already have taken effect, so the outcome stays `completed`, nothing is
  re-issued, and a failed or stopped run is not flagged.
- **An unverified model pin** — a completed run whose effective pin
  (`requested_model`) is set, not `auto`, while `resolved_model` ends `""` (never
  reported, or a fallback swap onto `auto`)
  (`SubagentInfo.served_model_unverified`) gets one ``⚠ Agent `<id>` has its
  served model unverified…`` line on the lone completion event and under its
  digest entry, a `served_model_unverified` field on the `spawn_sub_agents`
  record, the same line ahead of a `spawn_status` result, and
  `served_model_unverified` on `GET /api/spawn/{id}` (`constants.UNVERIFIED_MODEL_NOTE`).
  The dashboard's downgrade chip cannot fire there, since it needs a served id.
  The pin is not refused at spawn: the backend's model list can be stale.
- **A different model served the pin** — when `model_registry.is_model_downgrade`
  (the Python twin of the card's `isModelDowngrade`) finds the served id and the
  effective pin to be different models, `SubagentInfo.served_model_downgrade` is
  `model <served> (asked for <requested>)` with both ids unredacted, and `""`
  otherwise. It is redacted where it is emitted: the wave digest line and the
  lone completion event in `subagent_report`, and `GET /api/spawn/{id}` in
  `run_views`, which the `spawn_sub_agents` record and `spawn_status` read.
  A wave member's digest line shows it in place of `model <served>`, on
  any outcome. A completed lone run gets one ``Warning: Agent `<id>` ran on
  model …`` line on its completion event, a `served_model_downgrade` field on the
  `spawn_sub_agents` record, a `This agent ran on …` line ahead of a `spawn_status` result, and
  `served_model_downgrade` on `GET /api/spawn/{id}`. No pin, `auto`, an alias of
  the pin, or a difference that is only a routing prefix or version tail adds
  nothing. Notice-only, like the note above
  ([decision](../../decisions/2026-12-02-a-sub-agent-result-names-the-requested-model-when-a-different-one-served.md)).
- **Crew's tools withheld** — a claude run whose folder holds a `.claude` settings
  file Crew cannot govern starts with no `mcpServers` array at all (claude-code-provider
  spec, "A project-owned settings file"). When the session is established the run reads
  the session's `settings_withheld_reason` (off the loop): one clause saying why, without
  the remedy, since the parent is a model and the remedy is the person's. It is recorded
  as `SubagentInfo.crew_tools_withheld` (`_crew_tools_withheld_reason`) with no log line
  of its own, since the refusal already logged one. The run's own prompt then says Crew's
  tools are not in the session and why, in place of the MCP report's per-server list,
  which would call each withheld server "not configured" (`_spawn_mcp_notice`). On ANY
  outcome, not only a completed one, the lone completion event and the member's digest
  entry end with one ``Warning: Agent `<id>` ran without Crew's own tools… because …``
  line (`run_record.CREW_TOOLS_WITHHELD_NOTE`); the prompt and that line name the tools
  in the same words (`run_record.CREW_OWN_TOOLS`). `GET /api/spawn/{id}` reports it as
  `crew_tools_withheld` for a finished run, the `spawn_sub_agents` completed record carries
  it under the same key, and `spawn_status` puts the `This agent …` line ahead of the
  result.
- **Per-result turns kept** — each completion is still processed in its own turn,
  or in the running completion turn it was steered into (below), never buffered,
  to avoid a context-window blowup; the synthesis works over
  the already-condensed per-result turns.
- **Delivery-race guard** — `_subagent_deliveries_inflight` is incremented in
  `_subagent_done` from entry until the completion is queued/launched
  (try/finally). Because a concurrently-finishing sibling holds this count while
  it awaits the current turn (busy path), an earlier turn cannot fire synthesis
  before that sibling's result is delivered.
- **Steered into a running completion turn** (`dashboard/completion_steer.py`) — a
  completion that finds its parent tab busy is first steered into the running turn,
  at its next tool boundary, when all of these hold: the turn's prompt was a sub-agent
  completion (`slot._turn_takes_completion_steer`, set at turn start); nothing else
  was steered into it (`_turn_steered`, `_turn_foreign_steered`, `_pending_steers`);
  the tab is the parent's own, local, with no Stop hold; no older completion
  waits in its queue (`SUBAGENT_DELIVERY_KINDS`), so results keep their order; no
  job's report turn runs in it (`report_runs`); the running turn saves to memory
  (`_turn_out_of_memory` false); its prompt is in
  flight (`turn_prompt_in_flight`), so a turn not yet written or already in its tail
  takes none; and no run it carries may have been spawned by the running turn
  (`_spawned_under` equal to `turn_token(open_attempt=False)`; a spawn opens its
  turn's attempt, so none open means none spawned there), since a blocking
  `spawn_sub_agents` call returns that run inline. Nor a run whose report is kept out
  of memory (`child_report_mark`) or goes to a job (`report_agent_of`): its own turn
  carries that mark and that agent's approval mode. The write is the bounded steer
  every Crew-written notice takes (`deny_notice.steer_notice_into_refused_turn`), so
  only a harness that reports a steer consumed mid-turn writes it
  (`supports_refusal_steer`: kiro and KAS). The text goes as Crew's own
  (`STEER_ORIGIN_AUTOMATION`). It counts as delivered only when that live turn's
  steer-consumed echo names it (`steer_settle` equality,
  `steer_queue._on_steer_consumed`) before any quiet end (`nothing_to_do`, which
  answers nothing more): the in-flight count drops, its delivery marks
  are owed to that consumption and settled at once (`settle_drained_subagent_notices`,
  as the queue drain does), the report is acknowledged (`_report_delivered`), and its
  card row is drawn last (`meta.steer`, so the dashboard keeps the running turn's voice
  and draws it inside that turn, as a person's steer), so a failed card write costs only
  the card. The text the turn streamed before it is cut into its own segment first
  (`_cut_streamed_segment`, as a notice does), so it stays above the card once and the
  reply below holds only what came after. It adds no turn and no queue entry, but
  counts as one more result-bearing turn (`_synthesis_completion_turns`), and one that
  carries the final note marks the turn (`_turn_took_final_completion_steer`), so a turn
  that took several results drops the synthesis only when it ends on its consolidated
  reply (`_synthesis_final_turn_ran`), written after that steer (`_steer_break_owed`
  cleared). One deadline, `INJECTION_TIMEOUT` from entry, covers the write (at most
  `COMPLETION_STEER_WRITE_SECS`), the echo and the busy wait. Not written or the turn
  ended first: the ticket is dropped and the completion takes the busy path below.
  Past the deadline with the turn still running, the busy path queues it and the
  ticket keeps that queue id (`queued_as`): a later echo in the same turn removes the
  copy once (`queue_remove_by_id`) and delivers it there, with no second count; a copy
  already drained, deleted or edited delivers nothing more, so its own turn keeps the
  person's words. While the steer waits, the busy wait also ends at its echo, which then ends the route. A result is never lost and
  the worst case is one extra turn (#38872).
- **Cancellation** — a real user message draining first clears
  `_pending_synthesis` (user takes over); a newer in-flight batch defers
  synthesis until it too completes (only one synthesis fires, after all work).
- **Linked surfaces** — `SUBAGENT_SYNTHESIS_PROMPT` begins with
  `SUBAGENT_SYNTHESIS_PREFIX`, marking it a synthetic continuation that is NOT
  mirrored to Slack/Telegram as a user message (only its reply is delivered).

### Parent Session Discovery

The spawn tools name their parent with `mcp_core._resolve_session_key()`, the
shared client-side identity ladder (gateway-injected caller context, the signed
per-session token, `KIROCREW_SESSION_KEY`, then the gateway-published pid
mapping); [MCP: the shared-backend invariant](../../architecture/mcp.md#why-the-shared-backend-invariant)
owns that ladder and the strict variant that refuses an unsigned
`session_pid_<pid>.txt`. The session key flows through the `/api/spawn` endpoint as `parent_session`.

## Run state file (`state.json`) write model

**Decision: `state.json` stays a WHOLE-FILE rewrite.** No revision counter, no
compare-and-swap retry loop, no per-field or append-merge format. This is a
recorded choice, not a deferral.

**Why.** `state.json` is a run's artifact and evidence record. Scheduling's
source of truth is `tasks.db` (next section), which already carries generation
fencing. Building a second coordination protocol one layer below it would order
writes this file does not need, and would cost a format that `read_state`, the
tombstone pruner, the keep scan, orphan recovery and the legacy-record migration
must all agree on — an irreversible on-disk migration for a class with no
reachable defect today.

**The invariant that keeps the rewrite safe.**

> Every whole-file `state.json` write happens at a KNOWN site, and each site
> reachable from the event loop carries its own fence.

`update_state` and `update_execution_context` both read, merge, then land a
blocking fsync-and-rename. Two writers on one `agent_id` therefore interleave,
and the later one restores a snapshot predating the other's write — rolling back
fields *neither* writer touched, which is the damaging half. Off-loop callers are
serialized by the per-agent lock (`_STATE_LOCKS`). An on-loop caller must not wait
on that lock, because parking the gateway's only event loop behind a pool
thread's fsync is the `no-blocking-call-on-event-loop` class, so each on-loop
site carries its own fence instead. The spawn's creation write runs on a pool
thread (third and fourth rows), so no event-loop caller waits on the lock:

| Site | Fence |
|---|---|
| `_release_disk_sync` → `update_state` | off-loop from every event-loop caller: `release_conversation_async` runs the release's disk half (the `keep=False` demote and the session-file unlink) on a worker thread, so it inherits the lock, and holds the conversation in `_abandoned_state_writers` until that worker lands. The `SessionMap` forget stays on the loop and commits first |
| `promote_retention` → injected writer | probes the state lock non-blocking, returns `RETRYABLE` on contention |
| `create_agent_folder` → `update_execution_context` | off-loop from its one event-loop caller: `_log_spawned` hands `create_agent_folder` to a pool thread through `queue_record_write`, so the callee's unconditional lock serializes it like any off-loop writer. A caller with no running loop has no loop to hold and calls it inline |
| `create_agent_folder` → `_atomic_write` | creation path, on that same pool thread, where it takes the per-agent lock (retention promotion's on-loop probe reads `RETRYABLE` meanwhile). It still writes the initial file before any writer for the agent exists: the run waits for the write (`_await_spawn_record`) before it reads `info.error`, touches the folder or starts a writer, and the run's first tombstone queues behind it |
| every writer inside a run | goes off-loop and is drained through `_drain_state_writer`, inheriting the lock; it enters through `_write_state_off_loop`, or through `_write_finished_result_off_loop` for the run's ending (next row) |
| `write_finished_result` → `state_writer` | the run's ending: reached only from the worker `_write_finished_result_off_loop` hands `update_state` to (as `state_writer`), so it is off-loop, inherits the lock and shares the same drain, bounded even uncancelled |

`update_execution_context`'s other three callers are absent from that table
deliberately. `bind_session_execution`, `tighten_run_memory_mode` and
`write_run_agent` each reach it from a pool thread at every call site
(`asyncio.to_thread` or `drained_to_thread`), so the callee's unconditional lock
serializes them exactly like an off-loop `update_state` and needs no fence of its
own. An unconditional blocking acquire is a fence only off the loop, and every
caller of one is off the loop now; `_STATE_LOCKS` records the same at the lock
itself.

**What the spawn's write guarantees, off the loop.** `_log_spawned` hands
`create_agent_folder` to a pool thread (`seed_run_folder`) and returns; a write
inline on the loop would hold every chat for one fsync. Three things hold, each
by a wait. (1) *The run reads a decided outcome.* `seed_run_folder` leaves
`SubagentInfo._spawn_record`, resolved only after the write has landed AND the
loop has run `_log_spawned`'s second pass, which records what the write meant
(`_folder_seeded`, the crew-log opener, the stat and the audit row, in one
fixed order; or `memory_unavailable` on `info.error`). `_run_inner` awaits it
(`_await_spawn_record`) ahead of `_run_inner_impl`, so a failed write ends the
run before a session or a provider exists. (2) *No writer and no reader ahead
of the record.* Every writer inside a run starts after that await, and an
ending that lands earlier (a stop, a reap) queues its tombstone behind the
write. (3) *No acknowledgement ahead of the record.* `spawn_async`, the entry
every event-loop caller uses, awaits the same future before it answers, so
its caller reads a seeded run or the error. The synchronous `spawn` cannot
wait: called on the loop it is the queue pump's start of an
already-acknowledged row, or a test double's path, and the run's own wait
covers it. With no running loop there is no loop to hold, and the write and
the second pass run inline. `test_subagent_record_writes_off_loop` holds all
three.

**How the asymmetry closes.** By moving the remaining on-loop sites OFF the loop,
where each inherits the per-agent lock and needs no fence of its own — never by
changing the on-disk format. The ON-LOOP rows are therefore expected to shrink
and never grow. A new row is admissible only as a site that runs on a pool thread
behind the same drain and lock, like the run's ending above.

**Enforcement.** `test_subagent_state_write_model` is a static AST gate over
`kiro_crew` source. It pins the write-site census with a per-site call count, so
a new write anywhere fails and its author must state the fence; it separately
refuses any write sitting directly in an `async def` body, of which there are
none. Every current site lives in a *synchronous* function that a coroutine
calls, which is why the gate pins sites rather than trying to decide statically
whether a given call runs on the loop.

**What the gate does not check.** The fence column above is prose, derived by
reading each call site's callers; no test re-derives it. A site that moves on or
off the loop keeps the same `(module, function, call)` key, so the stale-entry
test cannot see a fence go out of date — only a site that moves or disappears
entirely. A commit that changes a site's loop status therefore updates that row
in the same commit, and a commit that takes the last on-loop site off the loop
deletes its row, which is how the census shrinks. The gates' own assertions are
pinned by meta-tests that drive each gate against a census or a site list that
must fail it, so dropping an assertion reddens the suite instead of quietly
disabling the gate.

## Durable task queue (`kiro_crew.taskq`)

Specified in [taskq.md](taskq.md); this section is the manager's side of it.

- **Store.** `SubagentManager.__init__` opens `$KIROCREW_HOME/tasks/tasks.db`
  through `taskq.open_default_store` (schema → legacy import → reconcile) when
  `agent.task_queue_enabled` is true. With a running event loop, the constructor
  schedules `_initialize_taskq`: `asyncio.to_thread(_open_taskq)` owns config,
  SQLite open, integrity checking, migrations, import, reconcile and wait rebuild.
  It attaches the result on the loop only after that work finishes. Until then,
  spawns return `task_store_unavailable`; `wait_taskq_ready` lets startup await
  attachment without cancelling the worker, and is also the point at which the
  gateway binds the runner admission to the now-existing dependency coordinator
  and runs its adoption sweep ([taskq.md](taskq.md) § Runner adapters).
  `dependency_coordinator_async()` is the loop-side accessor that builds the
  coordinator on the store's writer thread, because the first build rebuilds the
  wait schedule from every waiting row; the run loop's own dependency arms
  (`_run_inner`'s coordinator read and `_yield_for_dependency`) take it, and the
  gateway calls it as `_ensure_subagent_coordinator()` before each loop-side
  wiring pass so the sync `dependency_coordinator()` those passes read is a
  hit on the built one. Synchronous constructors without a
  running loop open inline, as does a loop caller under
  `SpawnAdmissionCoordinator.open_store_off_loop=False` (the test suite's root
  fixture, next to `pump_off_loop`; `test_taskq_startup.py` turns it back on to
  pin the worker path). A store that cannot be opened while the
  queue is ENABLED is recorded as `_taskq_unavailable` and every `spawn` /
  `spawn_async` is refused typed (`error_code=task_store_unavailable`, the
  cause in `error`) -- accepted work must never live only in memory. That
  refusal is fail-closed but NOT until the next restart: `_taskq_init_task` is
  re-armed from the reaper sweep (`taskq_reopen_if_due`) on the shared recovery
  schedule until the open succeeds, with `_taskq_reopen_attempts` /
  `_taskq_reopen_at` as its state and `taskq_arm_reopen` -- called by whoever
  recorded the failure, off the loop -- as the one place the deadline is set. The
  retry deliberately does NOT live inside `_initialize_taskq`: the gateway boot
  path awaits `wait_taskq_ready`, so a loop there would hang boot instead of
  recovering. `_initialize_taskq` also never un-attaches: a re-open that comes
  back empty leaves an attached store alone. Why re-opening mid-life is the boot
  open repeated: [taskq.md](taskq.md) § An enabled queue never falls back.
  `agent.task_queue_enabled=false` is the one way to run on the in-memory queue
  alone; `_taskq is None and _taskq_unavailable is None` is the test for "legacy".
- **`spawn_async` (event-loop callers, `POST /api/spawn`).** `prepare_spawn`
  runs every policy gate and returns a `PreparedSpawn`; the row is written on
  the store's writer thread (`TaskStore.run`); then `spawn(**params,
  _preassigned_id=id, _store_accepted=True)` starts the run. The SQLite lock
  wait never blocks the loop and the caller is acked only once the row exists.
  **Batch accounting happens exactly once, on the FIRST entry** (`not
  _from_queue and not _store_accepted`): the prepare pass counts the member,
  so a member `prepare_spawn` refuses is counted like any other refusal and
  `/api/spawn`'s `counted: true` is true for it; the `_store_accepted`
  re-entry and a drained row never count again. **The mutable policy gates
  (cwd allowlist, governance, the parent spec's allowlist) run before
  anything starts, after the commit and the memory read**: on the first
  entry, on the second half of every memory read (the `_store_accepted`
  row's included), and again when the pump drains a stored row (the re-check
  before dispatch). Only the `_store_accepted` row's first pass skips them,
  straight after `prepare_spawn` ran them: it never starts the run itself, it
  stops at the memory read or leaves the row queued. With the runtime fabric on,
  a floor lifted by default still stops it at the read
  (`gate_memory_read.floor_verdict`), so its re-entry vets it again; the lift
  only leaves the reading unjudged. The claim await
  (`store.run(self.taskq_claim)`) is NOT re-vetted: its second half re-enters
  with `_claimed` set, and the gates do not run again. A refusal of a row that
  already exists -- a committed `_store_accepted` row not yet claimed, or a
  drained row -- marks it `failed` in the store in the same step
  (`_refuse_row` -> `taskq_fail`), so the caller's verdict and the store's
  agree and no refused work stays executable. Capacity is never a refusal for a
  committed row: a prevalidated app spawn (`_agent_prevalidated`, the SpawnSDK)
  that finds no slot queues like any other row, with the flag CLEARED in its
  queue entry so the drain re-validates the agent and re-proves app ownership
  (`_validate_app_agent_ownership`, the SpawnSDK's filename-prefix test) before
  starting; an entry that fails that re-check is refused and its row failed.
  The durable row never carries the flag at all (`taskq_build_record` strips
  it; `_window_entry` drops it from any row that still holds one), so a start
  rebuilt from the store -- window refill or restart -- runs the same gates
  (`test_overload_integration_glue_spawn_queue.py::test_durable_row_never_carries_prevalidation`).
  `approval_mode` is the OTHER process-local param and is stripped by both, for
  the same reason at higher stakes: an ad-hoc `approval_mode="auto"` skips the
  spawn gate AND pre-approves the run's tools, so a row carrying it replays one
  request's consent into a start nobody authorised. A row is written by one build
  and started by another, which is why the READ side strips it too rather than
  trusting the row (`test_taskq_admission_integration.py::test_a_row_on_disk_carrying_auto_approval_faces_the_spawn_gate`
  drains a row that still holds the grant and asserts the approval callback ran).
  The value stays recorded in `scope_ref`, which the schema defines as references
  rather than grants and which no start path reads. One in-process exception: the
  process that ACCEPTED a durable row keeps its `approval_mode` in
  `_held_approval_modes` (keyed by the freshly minted run id) for as long as the
  row waits, and its window refill (`_refill_apply`) puts it back on that row's
  entry. That is the same request's consent, which an entry that never left the
  in-memory window carries anyway; without it a held or deferred App Kit spawn
  would drain into a prompt nobody can answer. It is dropped when the row
  registers, is refused or is stopped (`_forget_pending_start`), and a restart
  replays the row without it, as above.
- **A run id is 16 hex characters, minted at one site**
  (`SubagentManager._mint_agent_id`, `_RUN_ID_HEX_CHARS`; the gate, the
  continuation coordinator and the wave digest all call it and none of them
  draws). The width IS the uniqueness argument: 16 hex characters are 64 bits, so
  2000 spawns on one host collide with probability about 1 in 10**13. At 8
  characters it would be 32 bits and about 1 in 2,100, and a collision
  does not read as one -- identity is assigned before registration, so the caller
  is handed the id and the accept then fails on the duplicate primary key,
  reaching the user as `task store write failed`, naming a subsystem that was
  working correctly. A narrow id plus a uniqueness check is the alternative, and
  it is more mechanism for less: the check would have to know which ids are
  taken, a durable task row outlives the process that wrote it, and the spawn
  path cannot ask the store because taking a task-store connection on the event
  loop is refused (`kiro_crew.on_loop_db`). Nothing pins the width -- every
  consumer prints the id or passes it through -- so 8-character ids already on disk
  stay valid; `spawn_status`, `spawn_continue` and the dashboard
  wave roster read both.
- **Wakes.** Only `resume_grant` writes `running` (`wake_wait(to=running)`,
  slot reserved, runtime resident) — and the landed wake is the PRECONDITION
  for the publish: the pump reserves the lane slot on the loop
  (`resume_reserve`), the wake runs on the writer thread
  (`resume_grant_async`), and `_slot_released` / `_wait_record` /
  `_taskq_generation` / `_resume_event` are written only from its result. A
  wake the store could not reach releases the reservation, leaves the run parked
  with its wait intact, and re-arms the request through `_rearm_resume` after
  `_RESUME_REARM_SECS` (1 second), because no other caller re-issues a one-shot
  wake; the waiter's own bounded `_await_lane_resume` timeout still ends the wait.
  So the no-overshoot invariant above is unchanged and a grant is never reported
  for a slot the store does not back. Only a row that moved out of this run's
  wait and a run that ended while its slot was reserved release with
  `retry=False`. The publish re-tests the run's LIVENESS across that split for the same
  reason it re-tests the row: a reservation is not a grant, `resume_reserve`'s
  own `done` / `reaped` / `user_stopped` gate ran on the near side of an await,
  and the pump reserves EVERY queued resume in one synchronous pass before
  granting them one at a time — so a run whose entry sits behind another's can
  end while its own slot is already reserved. `yield_slot` spent that run's
  one-shot release token, so publishing `_slot_released = False` onto it charges
  a lane slot no terminal path can hand back and the cap falls by one per such
  resume. `_resume_publish` gives the reservation back instead, never with a
  re-arm, and adopts a wake that already LANDED even then, so the run's own
  terminal write is fenced by the generation the row now carries rather than by
  the stale one. The row-state refusal beside it reads the same way: `retry=False`
  says the row is not this run's to resume any more, NOT that the row left a wait.
  A row still IN a wait passes `retry=False` too, because the only wait state that
  can reach the refusal is one a re-dispatch entered under a newer generation, and
  re-arming would ask the pump for a lane slot on another owner's row once a second
  until the waiter's own bound gave up. `resume_reserve` reserves nothing while gateway admission is CLOSED (the
  updater's boundary, [session.md](session.md) § APIs (`pause_turn_admission_for_update`)): the run stays
  parked with its wait intact and the same `_rearm_resume` asks again, because a slot taken
  behind the census the updater just read is work a restart would interrupt
  mid-turn. The window refill answers the same gate — a row hydrated into
  `_queue` after the close would only be refused by the spawn gate, and left on
  disk it is the next boot's work. A live parent whose last child ended stays
  `waiting_children` (`on_child_terminal(defer_wake=True)`) until the pump
  grants its slot; every other wake lands in claimable `retry_wait` (see
  `taskq.md` § Waits). `taskq_excluded_ids` keeps the refill from claiming a
  row whose run is live in this process.
- **`_queue` is a bounded window**, never the whole backlog. It holds at most
  `agent.task_dispatch_window` (64) dicts — the same dict shape as an in-memory queue entry,
  `_preassigned_id` included, plus `_lane` on entries the refill brought in
  (popped before `spawn(**params)`) — and `_drain_queue_impl` refills it
  lane-fairly from the store at the start of every pump and after every pop
  (`taskq_refill_window`; see § Fairness lanes and the child reserve). A new
  spawn joins the window directly only when there is room AND no older row
  waits outside it (`taskq_should_window`), so dispatch is FIFO inside a lane
  across the boundary. `queued_count_for` /
  `has_pending_work_for` / `batch_members_pending` / the stuck-wave and
  digest-hold sweeps /
  `cancel_for_parent` / `cancel_for_teardown` all add the store-only rows
  (`taskq_overflow`, `taskq_batch_pending`, `taskq_pending_ids_for`; the teardown
  fences its read with the ids the snapshot's fence recorded as accepted after it). An event-loop caller takes the
  `*_async` sibling instead — `queued_count_for_async` /
  `has_pending_work_for_async` over `taskq_overflow_async`,
  `taskq_pending_ids_for_async` for `cancel_for_parent` and `cancel_for_teardown`, and
  `batch_members_pending_async` / `_sweep_stuck_waves_async` /
  `_sweep_digest_holds_async` over `taskq_batch_pending_async` (the reaper and
  the gateway's completion consumer are the coroutines that hold them) — each of
  which snapshots the
  in-memory exclusion set on the loop and runs only the `count_pending` /
  `list_pending` / `fetch_pending_by_batch` half on the store's writer thread.
  `queued_run_async` / `queued_runs_async`, which the spawn status and list
  routes read, take the same split, and the queued count counts `admitted`
  rows no run is registered for (`count_pending(include_admitted=True)`).
  Each wave helper's own split is the same: the candidates come from manager
  state on the loop (`_batch_pending_in_memory`, `_stuck_wave_candidates`,
  `_expired_digest_holds`) and only the per-wave store read is offloaded. The
  sync entries stay for the sync callers.
- **A store-only count answers "some" while the store cannot be read, never
  "none".** No store at all is a queue with no rows in it; a locked, busy or full
  one is a queue whose rows nobody can see, and only the first is evidence that
  nothing is waiting. So `taskq_overflow` / `taskq_overflow_async` answer
  `taskq_bridge.UNKNOWN_PENDING` (1) on a `TaskStoreUnavailable`, and
  `taskq_batch_pending` / `taskq_batch_pending_async` answer True. Every consumer
  is a fail-closed PREDICATE — the attached-children guard before a session
  teardown (`chat_utils.subagents_attached`, whose own `except` arm therefore
  covers a probe that raises for some other reason rather than this one), the cron
  reset-deferral guards (`has_pending_work_for`), Slack's pending probe, and the
  wave digest, whose bookkeeping is PRUNED when it closes so an early close is not
  one wrong message but a SECOND digest for the same batch. Two readers take
  `taskq_batch_pending` with OPPOSITE polarity and True is the safer failure for
  both: `_sweep_stuck_waves` skips its reconcile (the next sweep re-examines the
  wave), and `_sweep_digest_holds` — reached only for a hold already past
  `DIGEST_HOLD_SECS` — forces the partial digest out, so the price is a chunk that
  may race the wave-close flush rather than every finished sibling's result staying
  undelivered for the length of the outage. The queue-depth chip does not take this
  answer: its reader (`taskq_chip_overflow_async`) answers `None` and the chip
  publishes nothing until a retry reads the store. `taskq_pending_ids_for` is the
  exception and stays `[]`: it enumerates ids to cancel, and inventing one would
  cancel a row nobody read. Pinned by
  `test_taskq_admission_integration.py::test_an_unreadable_overflow_keeps_the_attached_children_guard_closed`
  and `::test_an_unreadable_batch_read_holds_the_wave_open`.
- **Claim before registration.** `taskq_claim(agent_id)` runs right before the
  info is registered; it returns `(generation, proceed, reason)`. With
  `proceed=False` the reason decides what happens:
  - `CLAIM_UNAVAILABLE` — the store could not be reached for the claim. The row
    stays queued (an unclaimed start would hold no lease reconcile could fence),
    spawn returns a `queued` info, and the drain runs again after
    `taskq_admit_wait_secs()`.
  - `CLAIM_RETAINED` — the row is already admitted under this process but its
    post-claim durable check could not finish. The admitted generation and
    reservation are kept, spawn returns a `queued` info, and the retained-claim
    retry pass owns the wake.
  - `CLAIM_REFUSED` — the store knows the row and refuses it (cancelled while
    waiting, or claimed by another dispatcher): spawn returns a
    `queued`+`done`+`user_stopped` info without registering and the drain takes
    the next row.

  A row the store never saw (a legacy in-memory entry, as tests inject), or no
  durable store at all, proceeds with generation 0; a row this dispatcher already
  admitted on an earlier pass keeps its generation. The generation is stored
  on `SubagentInfo._taskq_generation`.
- **State marks.** `starting` when the run task (or the approval prompt) is
  created; `running` at the run's first stream event addressed to its own session (`ensure_running_marked`); terminal via
  `_claim_finalize` → `taskq_settle` (`user_stopped → cancelled`, `error →
  failed`, else `done`, `result_ref` = the run's `result.txt`). Because the
  one-shot report token is the writer, exactly the reporter of the outcome
  writes it, and a stale generation (a superseded dispatch of the same id) is
  fenced out by the store.
- **The settle's PROPAGATION is owed by the reporter, not by the row's write.**
  Both settle paths have the SAME three arms — committed, `TaskStoreUnavailable`,
  unexpected exception — and the propagation runs on all of them, because the
  one-shot `_claim_finalize` token means a propagation this settle skips is one
  nothing anywhere retries: a waiting parent is left parked on a wait no wake
  will ever end, and a cancelled parent's children keep running unnoticed. The
  unexpected-exception arm costs more than the propagation, which is why neither
  path may let one leave: the token is already spent when `taskq_settle` runs, so
  an escape loses the TERMINAL REPORT too — the claimer never sees True, reports
  nothing, and no second claimer can. Both halves decide from the child ID they
  are handed rather than from the child's row (`on_child_terminal` adds it to the
  terminal set itself), and both absorb a store outage of their own.
- **The one arm that does NOT propagate is the one where the reporter is not the
  owner**: `taskq_superseded_by_live_owner` — the terminal write was refused AND
  the row now carries a newer generation AND is not terminal. A live replacement
  holds a `_claim_finalize` token of its own, and here the propagation is not
  merely redundant — because `on_child_terminal` takes the report as the
  evidence, it marks the child terminal and wakes a parent awaiting it as its
  last child WHILE the replacement is still running. The predicate is the row's
  LIVENESS, never "my generation is stale", because the other two refusals still
  owe the propagation: a transition the table refused from a PARKED row
  (`retry_wait -> done` is closed) leaves the row at this run's own generation,
  so nobody else will ever report it; and a fenced row that is already TERMINAL
  was settled by another owner — the shape of an operator cancel through
  `/api/tasks`, whose `store.cancel` bumps the generation — where re-running the
  propagation decides the same thing (`on_child_terminal` rebuilds the terminal
  set from the store) while skipping it parks the parent until the next boot's
  `WaitLedger.rebuild`. One row read, shared by both paths and reached through
  `store.run` on the posted one; an unreadable store answers "not superseded",
  since an outage leaves this generation on the row. Pinned on both settle paths
  by `test_taskq_admission_integration.py::test_a_terminal_write_the_store_refused_still_resumes_the_parent`
  and `::test_a_fenced_settle_propagates_unless_a_live_owner_holds_the_row`.
- **Cancel.** The store row is cancelled FIRST (`taskq_cancel_queued`, which
  also returns the params for a store-only row so the queued-stop report is
  whole), then `_unqueue_impl` drops the window entry. A single `cancel` takes
  the store phase itself and hands it to `_unqueue` (`store_cancelled=True`), so
  its report knows whether the cancel landed. Stop all keeps that order for a
  whole pass in one writer-thread job (see `cancel_for_parent`). `cancelled` beats the drain in either
  order (see taskq.md § Atomic claim). It matches UNSTARTED entries only: a
  `_resume_id` entry carries a resident run's own id, so an id match cannot tell
  the two apart, and both callers would then convert a live or already-reported
  run into a synthetic queued terminal — `cancel`'s fall-through for a `done` or
  absent record (a resume entry outlives its run's terminal; nothing on that path
  withdraws one) and the parent sweep. Pinned by
  `test_overload_integration_glue.py::test_cancel_never_reports_a_queued_stop_over_a_run_that_already_ended`.
- **Restart.** `start_reaper` calls `taskq_boot_dispatch`, which arms one pump
  wake-up when persisted rows are pending. Rows in `queued` re-dispatch under
  their original ids and params; rows a dead incarnation had `starting`/`running`
  are settled by reconcile — a subagent's default side-effect class is
  `unknown`, so such a run ends `unknown_side_effect` (never silently re-run)
  unless its artifacts prove an outcome (`taskq_artifact_probe`): a readable
  tombstone's recorded outcome, then its cause; with no tombstone, or cause
  `gateway_restart`, `done` when `subagent_persistence.result_is_whole` holds.
  The existing orphan reconciliation still delivers the notification.
- **Boot rows wait for the memory fence.** That boot wake-up is armed while the
  gateway is still inside its memory barrier, so the gateway builds the manager
  with `defer_queue_dispatch=True`: `_queue_dispatch_held` makes
  `_drain_queue_impl` refuse every pass, claiming nothing, and
  `release_queue_dispatch()` — called only from
  `_start_subagent_dispatch_after_memory_ready()` once the fence is ready — opens
  the pump and drains whatever accumulated. A manager built without the flag
  (tests, tools) pumps as soon as it can. The first refused pass logs one debug
  line naming the queue depth and store state, so a hold that is never released
  is visible instead of presenting as rows accepted but never claimed.
- **Memory pressure defers.** See admission order step 4. SEL outcome:
  `deferred_low_memory`, durable or not (`deferred_lane_share` for a start the
  per-lane memory share holds); no capacity outcome is a refusal
  (`test_spawn_admission_verdict_census.py`). The macOS kernel pressure
  hold is a capacity-style wait (step 5), audited `deferred_memory_pressure`.
- **A memory deferral has a max wait** (owner decision, RFC Q10):
  `agent.subagent_queue_max_wait_secs`, default
  `DEFAULT_SUBAGENT_QUEUE_MAX_WAIT_SECS` (1800 s), `0` for no bound, read live
  (`LIVE_CONFIG_PATHS`, adopted by `apply_limits`; no restart mark). Each re-park
  writes `now + admit_wait`, so on its own a deferral renews itself for as long as
  the host stays short. The pump ends it: at the END of every pass, after that pass
  has re-checked and re-parked what it picked, `taskq_expire_memory_waits_async`
  (the inline pump calls `taskq_expire_memory_waits`) reads
  `TaskStore.deferred_longer_than` -- `queued` rows still parked that have spent
  the bound PARKED in their current wait (the `deferred` events after the row's
  last `claimed`/`transition`, each counted from its `ts` to its `until`) -- and
  fails each one in the same writer-thread call, fenced by the generation it read.
  Each `finish` commits on its own, so a store refusal partway through never
  discards the rows already failed: their reports are still made (no later read
  names them -- the sweep reads queued rows, the replay another incarnation's).
  A refused `finish` ends that sweep and leaves the row and the rest queued for
  the next one.
  A memory wake that brings a parked row forward (`TaskStore.expedite`) writes
  no event and leaves the row unparked, so it accrues nothing until its next
  deferral starts the next span.
  A re-check does not restart the clock; a claim does. What is measured is parked
  time, not time since the first deferral: a row whose deferral merely LAPSED is
  eligible again and waits for a slot, so it is not ended, and the time it spends
  that way does not count once it is parked again (a row held back once, then
  queued for 30 minutes behind a full cap, is not ended by its next memory
  re-check). The cost is in the other direction: a pass picks one row, so a long
  backlog of deferred rows is re-checked one stagger apart, and the time a row
  spends eligible waiting for its re-check is not counted either. Live runs,
  accepts in flight and rows the pump has popped are excluded. Each failed row is reported
  through `_report_queued_stop(params, error=QUEUED_WAIT_EXPIRED_TEXT)`: the
  queued-stop report with `never started: waiting for memory (not enough memory freed up in time); retry once memory frees up` as its `error`
  (`LANE_SHARE_NEVER_STARTED` instead for a row whose newest `deferred` event
  carries the per-lane share's sentence; the store row is failed with the same
  text, and the owed-report replay reports each row with the error its
  terminal `transition` recorded)
  (outcome `failed`), so batch accounting, the digest and a waiting parent's wake
  are the stop's, and so is the depth: `_report_queued_stop` re-publishes the
  parent's queued depth itself, once per row and before the terminal record is
  built (the sweep emits none of its own), which reaches 0 once nothing else
  waits. The sweep's `failed` is the row's terminal write, so the report passes
  `row_settled=True` and its settle writes no second `finish`. Rows are bounded alike whether they were accepted by this process
  or restored from `tasks.db` (the clock is the store's event time). **The
  report survives the process that owes it:** the failure commits before its
  report runs, so it is written with `finish(..., report_owed=True)`, which puts
  the owing incarnation on the terminal `transition` event in the same
  transaction; once the report has reached the parent the mark is cleared
  (`taskq_clear_owed_reports` posts `TaskStore.mark_reported`). For a report
  the gateway delivered directly that is when the report task has returned
  True AND the route acknowledged delivery: `_report_delivered`, set where the
  report lands (`_inject_with_retry` once the parent's turn consumed it, a
  blocking tool's inline collection, a route with no conversation whose
  notification is its whole delivery, the reporter's own no-consumer and
  retired-parent skips). `taskq_clear_owed_report_if_delivered` clears on that
  acknowledgement and on nothing else, so a route that parks or swallows the
  report without saying so leaves it owed for the
  replay. One that returned False (the injection timed out, or `_on_done`
  raised), raised or was cancelled stays owed. So does one whose task returned
  True although the gateway gave up on the injection: a channel or cron
  parent's failed attempts are swallowed inside `_on_done` and never
  acknowledge. A report it PARKED is not
  delivered when its task returns: a wave member held for its digest
  (`_digest_held`), an announce queued behind a busy slot
  (`_delivery_queued`) or one handed to an idle slot's turn is then only in
  this process's memory. The synthetic record carries `_report_owed`, so the
  gateway hands the debt on as
  a `SubagentDelivery(..., report_owed=True)` with the digest's held deliveries
  or the announce's ledger entry, and the settle that delivers it
  (`_settle_digest_holds`, `settle_queued_delivery`) clears the mark instead of
  writing a `delivered` tombstone (the row has no run folder). The digest settle
  clears it only on the flusher's acknowledgement: it runs whenever `_on_done`
  returns, so when the gateway gave up on the digest's channel or cron
  injection (the flusher, the last member or the reaper's forced flush, never
  sets `_report_delivered`) it detaches the held expiries without clearing
  them, and they stay owed. A
  digest whose flusher reports to a parent a teardown retired clears the held
  expiry's mark, since its parent is gone. A process lost in between, or a report the
  shutdown drain cancelled, leaves the row owed, and the next start reports it:
  `taskq_schedule_owed_replay` (from `taskq_boot_dispatch`, from
  `_initialize_taskq` when the store attaches after the reaper started, which is
  the gateway's boot order and every re-open, and from each reaper sweep) runs
  `taskq_replay_owed_expiries_async`, which reports every `failed` row
  `TaskStore.owed_reports` names exactly as a live expiry is. It reads a page
  at a time, resuming after the last row it reported, and is marked done only
  once a page comes back short; a read the store refuses leaves the replay
  unfinished for the next sweep, and one in flight is never started twice. No
  replay runs while the gateway holds dispatch for its memory barrier
  (`_queue_dispatch_held`): a report injected then fails on
  `MemoryStartupUnavailable`, which the injector swallows, so the report would
  look run and its owed mark would be cleared undelivered.
  `release_queue_dispatch` schedules the replay instead. Rows
  this incarnation owes are never named, since their reports are in flight
  here. The guarantee is at least once: a clear that is itself lost (the store
  unreachable, or the process ending between the report and the write) makes
  the next start report the expiry again, never not at all. **A parent that ended is not rebuilt:** a parent-end
  teardown's store sweep stops every waiting row of that parent its snapshot's
  fence does not record, so such a row is cancelled, not expired. Between the
  snapshot and that sweep the row is still queued and can expire; an expired row
  whose parent has a teardown open and that the fence does not record
  (`CancellationCoordinator.accepted_before_open_teardown`; a fence whose store
  read was refused stays open until the reaper's retry lands) is added to
  `_teardown_cancelled_ids`, so its card ends but nothing injects into the
  retired conversation, while a successor's own rows under the same key report
  as usual. The fences are this process's only: after a gateway restart, an
  owed report of a parent torn down before it is replayed to that key like any
  restored row. A floor wait with no durable row (incognito or temporary
  memory, or the task queue off) is not in the store, so the gate bounds it
  itself: `_floor_waits` keeps its parked time the same way (each park from its
  start to its planned end, cut by now, so time waiting for a slot between
  parks is not counted), and the re-check that finds the host still short once
  that time reaches the bound ends it with the same `never started: waiting for
  memory`, through `_announce_rejection` like the pressure hold's expiry.
  `_forget_pending_start` drops the clock. The macOS kernel memory-pressure
  hold reads the same key for its own per-start and per-episode bound (*macOS:
  the kernel memory-pressure hold*). No separate "still waiting" notice is sent while a row waits: the
  queued card and `queued_wait_text` say why it waits until the bound ends it.
- **Nested tree.** `taskq_accept` sets `parent_id` (and inherits `root_id`)
  when the spawning session is `subagent:<id>` and that id has a row, so the
  store holds the S → A → B links a restart rebuilds from.
- **Waits (taskq.md § Waits).** `admission.yield_slot(info, WaitRecord)`
  releases the lane slot (`_release_slot` token, `_running_count -= 1`, pump)
  and writes the record (`running → waiting_*`, same generation); the runtime is
  untouched and its residency stays charged. `request_resume(info)` puts a
  `_resume_id` entry at the FRONT of the window; `_drain_queue_impl` grants it
  by capacity through `resume_grant` (`_running_count += 1`, store `wake` under
  a NEW generation adopted into `info._taskq_generation`). `resume_granted(id)`
  tells a caller whether the run holds its slot again. Events:
  `subagent_waiting`, `subagent_resumed`.
- **A re-armed resume belongs to the WAITER that asked.** A grant the pump
  refused is asked for again on a timer (`_rearm_resume`, `_RESUME_REARM_SECS`),
  and the timer checks ownership when it FIRES: an `info._resume_event` that is
  no longer the one it was armed under means the waiter is gone and it asks for
  nothing. `request_resume`'s own three gates do not cover that — a bounded
  `_await_lane_resume` that gave up is neither `done` nor holding its slot nor
  already queued — and it withdraws its QUEUE entry, which a `TimerHandle` is
  not in. Granted after the give-up, the lane slot is charged to a run whose
  `_release_slot` token `yield_slot` already spent, so nothing gives it back and
  the fresh entry re-arms in turn. A request made with no event of its own (the
  one-shot children wake, whose holder is a `/api/spawn/{id}/resume` long poll)
  keeps retrying. Pinned by
  `test_runloop_integration.py::test_a_rearm_outliving_its_bounded_waiter_grants_nothing`.
- **`waiting_children` (W3) is detected from the execution layer.** When a
  child registers or queues under `subagent:<parent>`, `taskq_child_registered`
  reads the parent's trusted in-flight tool snapshot (`_inflight_tool.tool_name`
  from `_meta.kiro`): a name ending in `spawn_sub_agents` means the parent is
  blocked on its children and has no runnable work of its own, so it yields
  with `WaitRecord.children(outstanding ids, tool_call_id)`; later children of
  the same call join the awaited set (`update_wait`). A parent that used
  `spawn_run` keeps running and keeps its slot. `taskq_settle` then calls
  `taskq_child_terminal`: the parent wakes on its LAST awaited child (each
  parent re-admitted individually, no tree-wide burst). A child with no store
  row (only a persistent run has one, so a temporary or incognito chat's
  children have none) is not known to the ledger; the wake is then decided from
  the parent's in-memory wait record (`_rowless_wait_is_over`). Each such child
  that ends during the wait joins the parent's `_rowless_ended` set, which a new
  wait empties, so an ending still counts after the child's record is evicted or
  dismissed. An awaited id counts as ended when it is in that set, was released
  as deferred, or has a done record; an id still queued or running keeps the
  parent waiting. `taskq_release_deferred_async` counts ended ids the same way
  (`_ended_in_memory`) on top of the store's terminal rows, so releasing a
  deferred child after its rowless sibling ended still resumes the parent. `on_child_failure`
  (params, default `continue`) `fail_parent` fails the parent now
  (`reason=child_failed`) and cancels the remaining children, children first.
  A CANCELLED parent cascades to its children (`taskq_cancel_children_of`:
  live runs through `cancel`, store-only rows through `cancel_tree`); a `done`
  or `failed` parent leaves them running. `taskq_expire_waits` (once per second
  on the pump path) fails waits past `deadline_at` and cancels their live runs.
  `spawn_sub_agents`' own blocking wait is this W3 record; its `still_running`
  return (wait expiry) stays as specified below and cancels nothing. The tool
  settles a member as held by a gate deferral when its read-back carries the
  gate's sentence (`reason_detail`), which a member with no durable row takes
  from its memory wait record. A member
  the tool settled because a gate deferral holds it is released explicitly,
  once, through `POST /api/spawn/{parent}/release-deferred` (callable only by
  the attested `subagent:<parent>` session itself). `taskq_release_deferred_async`
  adds the named ids the wait awaits to the run's released set and requests the
  resume once every other awaited child has ended; a sibling's terminal
  propagation does the same when only released children remain. The wait
  record is not edited, and a later wait of the same run never awaits a
  released child again.

## Fairness lanes and the child reserve (RFC §6, §13 Q3 / Q5)

The dispatcher's order is not global FIFO. The store side is in
[taskq.md](taskq.md) § Fairness lanes; this is the manager's side
(`subagent_manager/admission/fairness.py`).

- **Lane of a spawn.** `lane_for_session(parent_session_key)`: a
  `subagent:<id>` key walks the live parent chain (`_agents`, then the store
  row) to the root session; any other key is a root and maps by
  `lanes.lane_key_for` (cron / hook / heartbeat / background / empty →
  `system`). Entries the refill brought in carry the row's `lane` as `_lane`.
- **Pick order (`pick_window_index`).** A queued resume (`_resume_id`, FIFO
  among resumes) first — its run is already resident — then `LaneScheduler`
  weighted round-robin over the lanes with eligible window entries, oldest
  head winning a tie. `_drain_queue_impl` pops that index, not index 0. With
  only the child reserve left, "eligible" means nested (`entry_is_child`:
  `parent_session_key` starts with `subagent:`); when no window entry
  qualifies the window is topped up with `children_only` rows and the pick
  runs once more.
- **The lane weights also weigh memory.** The round-robin orders picks among
  rows already queued; it cannot stop one lane's wave taking every start memory
  allows. The per-lane memory share in the gate does (*Memory waits: event wake
  and the per-lane share*), from the same `agent.lane_weights`.
- **Refill (`taskq_refill_window`).** Every lane with a store row waiting gets
  its head into the window (a window full of one lane evicts that lane's
  YOUNGEST entries back to store-only — they are queued rows, refetched later
  in FIFO order — never a resume entry), then the remaining room is filled by
  `fetch_dispatchable_fair`. Two scheduler
  balances (`lane_scheduler()` for the pick, `lane_refill_scheduler()` for
  the refill) so the refill never spends the pick's credit.
- **The eviction has a floor, and it is not "keep every head"
  (`_evict_for_lanes`).** A lane keeps its head for as long as ANY lane holds a
  spare entry. A full window holding exactly one entry per lane has no spare, and
  there keeping every head frees nothing — so the `children_only` top-up hydrates
  no row, the slot the child reserve is holding open can never be filled from
  disk, and a tree waits on its own child for as long as the process lives, which
  is the deadlock the reserve exists to prevent. The youngest head goes instead,
  at most ONE per call, so the window churns by a single entry and that entry is a
  queued row the refill refetches in FIFO order. Pinned end to end by
  `test_fairness_lanes.py::test_reserve_pulls_a_child_into_a_window_holding_one_entry_per_lane`
  and directly by `::test_eviction_frees_one_lane_head_per_call_and_never_a_resume`.
- **An id stays pending wherever the row waits (`is_queued`).** A spawn the
  cap queued, or the memory / posture guard deferred, already returned its id
  but has no `_agents` row, and the eviction above moves a windowed row back to
  store-only. The app SDK's serial-lock done-probe (`spawn_sdk.build_done_probe`)
  reads an untracked id as done UNLESS `SubagentManager.is_queued` names it, so
  every such place must answer: a missed one releases the caller's guard and lets
  a duplicate of not-yet-run work be queued. `is_queued` is False for
  an id with a live `_agents` row, then True when any of three holds:
  - **`_queue`** names it (a fresh entry; a `_resume_id` entry is a resident
    run and never counts). The window add / pop and the eviction move it in and
    out.
  - **`_dispatch_window_ids`** names it. The pump adds the id when it pops a row
    (beside `_dispatching_ids`, the depth exclusion). It drops it when that one
    attempt ends: a refused or re-queued `spawn`, a claim that did not proceed,
    or the inner or outer `_unmark_dispatching`. A RETAINED claim is the
    exception and keeps it until `retry_retained_claims` settles the row.
    `_dispatching_ids` is dropped at every attempt end, retained or not. For a
    non-durable row (`incognito` / `temporary`, or no store at all) this set is
    the only record between pop and registration.
  - **`TaskStore.is_unstarted`** names it, for every durable row. The store
    keeps an in-memory index of the ids in a claimable or `admitted` state (the
    `_SQL_UNSTARTED` set `count_pending(include_admitted=True)` reads). It loads
    the index at `open` and updates it after the commit of every state write
    that can cross that set: `accept`, `insert_if_absent`, `transition` (and so
    `finish` / `advance` / `enter_wait`), `cancel`, `wake_wait`. A `claim` stays
    inside it (claimable to `admitted`). So the cap's store-only
    branch, a pressure deferral at accept (sync `spawn` or `spawn_async`) or at
    drain time (`park_defer`), the eviction and a retained claim all stay named
    without a manager-side add. Every terminal write unnames the row: settle,
    queued cancel, boundary cancel, `cancel_tree`, wait expiry. The manager
    keeps no set of its own for this, so a new path that moves a row on disk
    needs no extra bookkeeping. The read is a set lookup under a lock that no
    I/O is ever done under, never SQLite, because the probe runs on the gateway
    loop. A write by another connection on the same file is not seen until the
    next `open`.

  Pinned by `test_taskq_admission_integration.py::test_is_queued_*` and
  `test_taskq_store.py::test_unstarted_index_*`.
- **`CapacityView` (`capacity_view()`).** One reading per decision:
  `cap_total` = `_max_concurrent`, lifted to `min(user_max_concurrent,
  adaptive_floor + child_reserve)` ONLY while a parent is in
  `waiting_children` AND `_adaptive_cap` is set (a cap the user or a test
  pinned is never lifted); `roots_cap` = what a depth-0 start may fill:
  `cap_total - child_reserve` while the reserve is active (a nested row or a
  resume is waiting for a slot), else the whole cap, and never more than the
  unlifted cap. `any_slot` gates children and resumes; `root_slot` gates
  roots. `_should_stagger_queue_impl` reads `any_slot`; `spawn_impl`
  additionally queues a root that `root_may_start()` refuses. A parent that
  merely waits while its children RUN reserves nothing — unrelated sessions
  fill the cap (RFC §14.3). `agent.child_reserve=0` disables the rule.
- **Why the reserve.** A parent that yields holds no slot, so the rule bites
  when starts compete: with cap 2, S → A → B and roots R1, R2 queued, S yields
  for A, A takes the reserve while R2 waits; A yields for B, B takes it; B
  ends → A's resume, then S's, before R2. Roots fill the cap again once
  nothing nested is pending. Under an adaptive squeeze to 1 with a parent
  waiting, the child gets a second slot the roots never see, so the tree
  progresses instead of waiting behind a root's whole run.
- **No checkpoint-pause (RFC Q3).** A dedicated-runtime parent that waits on
  its children keeps its resident process and its host charge; nothing closes
  or resumes that runtime, and no flag or seam for it ships.
- **Resume hold (`wait_resume_granted`, `GET /api/spawn/{id}/resume`).**
  Between the store `wake` (last child ended) and the pump's grant the parent
  must not be handed its tool result. `wait_resume_granted(id, timeout)`
  awaits the per-run `_resume_event` that `resume_grant` sets (one event per
  wait; retired on the grant); True at once for a run holding its slot or
  unknown here. `dashboard/handlers/spawn_resume.py` serves
  `GET /api/spawn/{agent_id}/resume?wait_secs=N` (held server-side up to
  `MAX_HOLD_SECS` = 8 s, under the MCP client's 10 s GET timeout) →
  `{known, granted, slot_released, resume_pending, done}`, and
  `GET /api/spawn/lanes` → `admission.lane_snapshot_async()`. Both refuse a
  dashboard session that is neither the owner nor an admitted teammate with
  403 `owner_only`; the tool's hold is an internal caller, which that gate
  leaves to its own transport.
- **Settings.** `FairnessSettings.from_agent_config(cfg.agent)` (cached on
  the manager for `FAIRNESS_SETTINGS_TTL_SECS` = 2 s; `set_fairness_settings`
  pins a value for live reload and tests): `lane_weights`, `child_reserve`,
  `adaptive_floor`.

## Scale Plumbing (60-100 concurrent agents)

Large waves must not flood the WS socket, the parent LLM's context, or the UI. The mechanisms below do not change small spawns: WS coalescing/replay-batching are inert below their thresholds; digest chunking applies uniformly to every multi-task wave (single-task spawns behave byte-identical to legacy):

- **Batch identity**: `spawn(batch_id=..., batch_total=...)` (threaded from `spawn_run tasks=[...]` — one 12-hex id per multi-task call — via `POST /api/spawn` transport params; survives the stagger queue). `spawn_batch_started {batch_id, count}` fires once per batch on its first started member; the id rides every WS frame (`base["batch_id"]`).
- **Event coalescing** (`subagent_scale.SubagentEventCoalescer`, wired in the gateway's `_subagent_event`): above 8 active agents, `subagent_tool`/`subagent_stalled`/`subagent_retrying` buffer per-agent (latest state wins, merged; retrying and stalled are one health state, so the later of `attempt` and `stalled: true` drops the other from the entry) and flush every ~1s as ONE `subagent_batch_update {updates:[...]}` frame to all clients; `subagent_chunk` text buffers append-concatenated (16KB/agent cap) and flushes as `subagent_batch_chunks {chunks:[...]}` to subagent subscribers only, with `subagent_thinking` buffered beside it under the same cap and sent in the same item as `thinking` (present only when the agent thought). `subagent_tool_result` goes to subagent subscribers only and is never merged: it decorates one row by id, which a latest-wins merge would lose. One for an agent with a buffered delta is held in arrival order (`_HELD_RESULTS_CAP`, oldest dropped past it; opening that row reads it back) and sent with the next flush, after its `subagent_batch_update`, since the card drops a result naming no row (a call whose frame a later one replaced in the buffer is never listed, so its result is dropped too); any other passes through at once. Lifecycle events (`spawn`/`done`/`recovering`/`injection_failed`/`batch_*`) are NEVER coalesced, and a `done`/`spawn` flushes buffered state first so ordering is preserved; a `subagent_retrying` for an agent with buffered text or thinking also flushes first, and one for an agent with a buffered tool field sends that agent's entry alone first, so the older chunk item or tool field cannot clear its retrying flag (the client applies an entry's `attempt` before its `tool`). Non-int active-count fails open to pass-through.
- **Chunked wave-digest completion injection** (gateway `_subagent_done`): every batch member is accounted per `batch_id` (this is the single completion consumer for all terminal paths). Every multi-task wave (`batch_total > 1`) delivers results to the parent queue-style: completed members are HELD, and every `SUBAGENT_DIGEST_CHUNK_SIZE` completions (default 10, env `KIROCREW_SUBAGENT_DIGEST_CHUNK_SIZE`, clamped 1..1000), or once the buffered text reaches 60KB, flush ONE `[Subagent batch completion event]` chunk digest — failures first with detail, successes as one-line `result_path` pointers; the member line that trips the size trigger remains whole, so one line may carry a chunk past 60KB; the final member flushes the remaining partial chunk. A 60-agent wave = 6 digest turns spread across the wave's runtime — bounded chunk size, incremental signal, and no straggler-gated mega-digest. Chunk buffers (`fail_lines`/`ok_lines`/`held_ok_deliveries`/`chunk_credits`) reset per flush; cumulative `ok`/`err`/`stopped` counts ride the final chunk's summary. **Spawn discipline**: non-final chunks instruct the parent NOT to spawn new sub-agents while batches are still arriving; the final chunk releases the gate ("finish processing all results before spawning follow-ups"). **Chunk order is FIFO**: the injection busy-check (`_injection_slot_busy`) treats a live `slot.task` — the claim assigned synchronously at dispatch — as busy in addition to `slot.running`, so a later chunk waits behind an injection that is dispatched but still inside `bounded_chat_turn`'s off-loop timeout resolution, instead of racing ahead of it or assigning `slot.task` over the earlier chunk's still-pending task. Single-task spawns have no batch identity and keep the plain per-agent injection. A batch member rejected at spawn (empty task, low memory, cwd, governance, bad agent) is counted as submitted AND announced through the done callback with its batch identity (`_announce_rejection`) — so a rejection that closes the wave still reaches the consumer and releases held sibling results (non-batch rejections do not announce; the caller gets the error synchronously). `batch_finished {batch_id, total, ok, err, stopped}` broadcasts for every batch regardless of size. **Wave liveness (lost-submission backstop)**: a member rejected before reaching `spawn()` or lost during transport is counted in every sibling's `batch_total` but never in `submitted` — un-reconciled, the count-driven `batch_members_pending()` wedges the wave forever. Three layers close it: (1) `api_spawn` marks in-process rejections/capacity with `counted: true` (preserved through the MCP client's error flattening); (2) `spawn_run` best-effort POSTs `/api/spawn/lost` for each explicit UNcounted rejection, which calls `record_lost_submission` — counts the member as submitted and announces a synthetic terminal failure through the completion consumer so the wave closes; uncertain transport failures are not immediately reconciled because the gateway may have accepted them; (3) the reaper's `_sweep_stuck_waves` (every sweep) force-reconciles uncertain or lost submissions when `submitted < expected`, all registered members are terminal, nothing is queued, and no submission progress (a `time.monotonic()` stamp aged against the reaper's monotonic reading, so a wall-clock step cannot move it) occurred for `_WAVE_STUCK_SECS` (1800s / 30 minutes — deliberately generous; it is a lost-submission backstop, not an execution deadline, and it only fires once every registered member is already terminal, so it never cuts a live member) — one lost member per sweep, converging across sweeps, each announced to the wave's parent: a registered member's, else the one the gate recorded for the wave's submissions (`_batch_owner`), so a wave whose members were all refused or dismissed still closes in its chat; this also bounds the `_batch_submitted`/`_batch_progress_ts` leak. Straggler-held partial chunks are bounded by the **hold deadline** (below), not by the member's hard ceiling.

- **Digest hold deadline (straggler escape hatch)**: both chunk triggers are event-driven — a COUNT trigger (`SUBAGENT_DIGEST_CHUNK_SIZE` pending completions) and wave close — so neither can fire while a straggler is simply *not finishing*. With the default count (10) above any wave size the concurrency cap realistically produces (2–5), the count trigger is unreachable and wave close becomes the ONLY flush: every sibling's finished result is withheld for the slowest member's entire remaining runtime, and a member that HANGS rather than fails withholds them for the full `_TIMEOUT_SECS` reap — up to 3 hours of total silence, indistinguishable from a dead session. The reaper's `_sweep_digest_holds` supplies the LATENCY trigger the count lacks (holding a member also arms a one-shot timer at `DIGEST_HOLD_SECS` that runs the same sweep, so a hold is released at its deadline rather than at the next reaper tick; the timer is armed one `monotonic` clock tick past the deadline and re-arms when it fires early, the reaper's sweep stays the backstop, and `cancel_all` cancels any timer still pending): when the OLDEST outstanding hold in a live wave ages past `DIGEST_HOLD_SECS` (default 120s, env `KIROCREW_SUBAGENT_DIGEST_HOLD_SECS`, clamped to `_TIMEOUT_SECS`; `0` opts back out to count-trigger-only), `force_digest_flush` announces a synthetic **flush-only** record through the single completion consumer — the same re-entry mechanism `record_lost_submission` uses, so digest composition, routing, and the held-tombstone settle contract stay in one place. The record carries the wave's `batch_id` but is NOT a member: `_digest_flush_only` makes the gateway skip every per-member side effect (terminal WS event, orchestration tracker accounting, `done`/`ok`/`err` counters, digest lines) and only force the pending chunk out. **Two knobs, two jobs**: the count keeps bounding digest SIZE for large waves; the deadline caps worst-case delivery LATENCY at every wave size. A wave whose members all finish within the deadline of each other still delivers ONE consolidated digest. The forced chunk is labelled honestly as a PARTIAL release (`k/k+1`, "N of M delivered, R still running.") and tells the parent to synthesize what it has rather than keep waiting. Every mid-wave chunk dates those counts in the sentence after that header ("These counts were taken when this digest was composed; a running agent may have finished since."), because a chunk can wait in a busy parent's queue while the remaining members finish. The header line itself is unchanged: a channel parent's replay row carries no meta and is classified by it. The card meta's `running` keeps the same composition-time number. Hold bookkeeping: the gateway stamps `_digest_held_at` (a `time.monotonic()` reading, aged against the reaper's monotonic `now`) when it holds a member and clears it when that member's chunk fires — deliberately separate from `_digest_held`, which is the restart-safety flag the run loop reads and which the sweep must never mutate. The sweep is skipped entirely when `batch_members_pending()` is False, so it can never race the real wave-close digest into a duplicate delivery.
- **Reconnect replay batching** (`ws.py`): more than `SUBAGENT_REPLAY_BATCH_THRESHOLD` (8) replay frames collapse into ONE `subagent_snapshot_batch {items:[{type, data}]}` frame; the client fans items into the per-frame reducers. A dashboard socket (never an app socket) then receives `subagent_replay_done {}`, which closes the in-memory part of the replay; the durable CREW LOG fold runs afterwards on the socket's replay queue, and its `subagent_done` frames add cards of their own. Before it subscribes, the client marks every card that is not a pending approval as unconfirmed (`clearSubagentsForSnapshot`) instead of dropping it; each replayed snapshot or done item reconciles into its existing card, keeping the card object when nothing changed and its tool-call timeline either way (a snapshot's `last_tool_call_id` reconciles the newest timeline row by id, so an approval that moves `tool_count` with no frame adds no row), and `subagent_replay_done` drops the cards the replay did not name. The durable fold may then send `subagent_replay_truncated` (see the persisted replay above), which the client SETS per slot it names (`subagentReplayTruncated`), resets on the next `clearSubagentsForSnapshot`, and clears for a slot on "Dismiss done" (`clearTerminalSubagents`).
- **Stall two-sweep confirmation** (`_maybe_flag_stall`): a quiet agent is flagged `stalled` only on the second consecutive idle reaper sweep, so healthy-slow agents do not amber at scale. [Idle-Stall Detection](#idle-stall-detection) owns the verdicts, the activity that resets suspicion and the cases that skip the confirmation.

**Retry endpoint**: `POST /api/spawn/{agent_id}/retry` re-spawns a terminal FAILED agent's original task (never running — would double work; never user-stopped — deliberately killed; native rejected). New id, no batch identity carried (a finished wave's digest is never reopened). Backs the UI's "Retry failed (N)" control. A failed run has at most one successor (`SubagentManager.claim_retry`, taken before the first await): a second retry, or a retry of a run already continued or whose `subagent:<id>` conversation another run holds, answers `409` with `code: "retry_superseded"` naming the run that owns the task. A retry that started nothing releases its claim (`settle_retry(old, None)`); one that started records the new id, and one whose start raised keeps the claim as `SUCCESSOR_UNKNOWN`, because its durable row may already exist. The other direction is symmetric: `spawn_continue` of a retried run answers `conversation_busy: run X was retried as run Y, which owns its task now`. A run whose record has left memory (a gateway restart, or evicted past `MAX_RETAINED_FAILED`) but whose state folder still exists answers `409` with `code: "retry_unavailable"`: the folder holds only the redacted task and not the run's approval mode, so a retry from it would not run as the original did, and the error names `spawn_continue` or a fresh spawn instead. An id with neither a record nor a folder answers `404`.
A failed follow-up (a run whose `conversation_key` names another run) is retried as a follow-up of that conversation, as a restart resume is: its task goes to `continue_conversation_async(<that run>, ..., cwd=recorded_cwd(<failed run>), _settings_from=<failed run>)`, so it keeps the conversation's context and the failed run's launch settings, and its conversation's run directory passes the spawn gate by the conversation key. A busy or gone conversation answers with the continuation's error, and the run stays retryable.
Both "Retry failed" controls, the subagent chip and the Activity panel, read
a `retry_superseded` refusal as already handled (`isBenignSupersededRetry`,
`website/src/api/apiError.ts`): their error notice counts only the other
rejections, and a batch refused only that way shows none.

Delivery debt captures the member id, elapsed time, and credits when a completion is queued or held for a digest. Settlement uses that immutable snapshot rather than the live manager entry, which may be evicted before the parent consumes the completion.

## Hook Integration

### PostToolUse Firing

The subagent loop fires `PreToolUse` and `PostToolUse` (on `EVENT_TOOL_RESULT`),
mirroring the dashboard's tool phases (`dashboard/chat_turn/tool_rows.py`, `tool_results.py`).
On every backend the Hooks page's `PreToolUse` hooks run fail-closed on a call's
permission request (`hook_runtime/hook_dispatch.py:permission_pre_tool_block`,
the ladder's spec-hooks floor) and can refuse it. What else runs depends on the
backend (`agent_sdk/spec_hooks.py:turn_spec_hooks`):

- On a backend that receives the agent spec's `hooks` itself, `PreToolUse` also
  fires informationally on `EVENT_TOOL_CALL` (`fire_tool_hooks`), which cannot
  refuse the call. It stays because a call the harness runs without asking gets
  no permission request, so a Hooks-page hook cannot refuse that call; a call that
  asks runs each Hooks-page hook twice, as on the chat turn loop.
- On an `ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS` backend (KAS, goose, opencode, strands) the
  turn is gated: the run's spec hooks join the Hooks page's on the permission
  request. The informational `EVENT_TOOL_CALL` fire is skipped on such a turn, so
  each hook runs once.
- On claude, codex and antigravity (`ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS` alone) the
  turn is not gated: it gets the spec's hooks on every event but `PreToolUse`
  (`spec_hooks.OBSERVER_HOOK_EVENTS`) and keeps the informational fire, and a
  spec that cannot be read leaves it with none.

The tool name is cached on `EVENT_TOOL_CALL` by `tool_call_id` and looked up
when the result arrives. The `Running: ` prefix is stripped so both hooks
receive identical tool_name strings. A raise from either fire is caught and
logged at WARNING, so a misbehaving hook cannot break the subagent loop. A hook
that exits other than 0 or 2 is logged once, as a WARNING with its
`failure_detail`, by `ScriptHookStore.fire()` itself.

### Starts take turns

Starting one session is some forty short steps on the default thread pool: reading specs,
steering and skills, resolving MCP servers, composing the context. The gateway is one
Python process, which runs one thread at a time, and most of a step is small file calls,
each of which hands the interpreter to any other thread that waits for it. With sixteen
starts side by side a third of the gateway's one core goes to that handing over, so a wave
takes longer to start than the same steps one after another, and every chat and page waits
in the same line. So the steps of these starts take turns.

`start_lane.StartLanePool` is the loop's default executor
(`executors.configure_default_executor`). A call that the loop submits under an open start
mark takes its turn: it begins when the step before it has ended, first come, first served.
Every other call runs as on any pool of that class, and a call submitted from a worker
thread is one of those. The line stands in front of the pool, so a step that waits holds no
worker thread and a long line takes none from the other calls. `start_lane.starting()`
marks the task that starts a session and `started()` ends the mark when its prompt goes
out. Three starts are marked:

| Start | Marked at |
|---|---|
| A sub-agent run | `subagent_parts/run_surface._run_inner`, ended in `subagent_manager/run_turn.py` |
| A chat turn that starts in the background, such as a worker's order or a completion | `dashboard/chat_runner.py`, when the turn starts at `StartPriority.BACKGROUND`, ended at the prompt's hand-off |
| The request an agent opens a worker session with | `api_session_control_create`, for the length of the request |

A chat turn that starts in the foreground, such as a message a person types in the
dashboard, is never marked, so it waits in no line. Neither is a start outside this table,
such as a cron job's own run. A person's start that nothing names, such as a queued message
they run after a restart, is a background one here as in the start queues.

One step at a time is right only while the steps compute. On a slow disk they mostly wait.
So while a step waits in the line or two run side by side, the pool compares every
`LOOK_SECS` (0.1 s) the CPU time the process used with the time that passed. Below
`BUSY_SHARE` (0.8) of one core, twice as many steps may run at once when one waits, up to
the pool's workers. From there on, half as many, down to one, whether or not one waits. A lane
with no step in the line and at most one running is back to one at a time. Measured with 32 starts whose steps each wait 80 ms and compute 3 ms: the last prompt
went out after 7.1 s, after 6.8 s on a plain pool, and after 82 s with one step at a time.

A turn is not a lock, and nothing may depend on holding it. Whatever the CPU does, at each
look a step that has run for `TURN_SECS` (0.25 s) gives up its turn and runs on beside the
next one, and a step that has waited for `WAIT_SECS` (1 s) begins. So two steps that need
each other slow down and never stop, and a step with a time limit of its own loses about a
second of it at most to the line. A step that begins can still wait for a worker when the
pool is full, as any other call does. Nothing is shared between the steps of two starts, so
no start reads an older answer than it would alone. Pinned by `test_start_lane.py` and
`test_start_lane_turns.py`.

With the Runtime Fabric on the marks are set and no step takes a turn: the loop's default
executor is the fabric's own (`enqueue_only_pool_fabric`), on which background steps give way
to a person's turn and not to each other ([session](session.md#resource-budget-gateway-mode)).

### Hook Payload Metadata

Three optional fields are passed to `ScriptHookStore.fire()` and the
`fire_tool_hooks()` wrapper when called from subagent context:

| Field | Source | Description |
|-------|--------|-------------|
| `subagent_id` | `SubagentInfo.id` | 16-char hex id of the firing subagent (None for parent) |
| `parent_session_key` | `SubagentInfo.parent_session_key` | Session key of the parent that spawned this subagent |
| `agent_role` | `SubagentInfo.agent` | Agent role name configured for the subagent |

All three default to `None` and are only emitted into `hook_event` when
truthy. Payloads are byte-identical for callers that do not supply them,
preserving backward compatibility for existing hook scripts.

The agent spec's own hooks also get `acp_session_id`, the child's own ACP session
id, on every event Crew fires them on (`AgentSpawn`, `UserPromptSubmit`, the
`SpecHooks` PreToolUse gate, `PostToolUse`, `Stop`); `None` before `session/new`.
What a hook sees: [memory-skills-hooks](memory-skills-hooks.md).

Caller sites:
- `subagent_manager/run_turn.py` (`_run_inner_impl`): passes all three at the
  informational `fire_tool_hooks` (PreToolUse, ungated turns only) and the
  `hook_store.fire` (PostToolUse) call sites; every turn passes them to
  `permission_pre_tool_block` through the ladder's `SpecHooks` floor
- `task_executor.py`: passes `parent_session_key` and `agent_role` (no
  `subagent_id`), with the same gated/ungated split
- `chat_turn/` / `llm_helpers_parts/turn_stream.py`: unchanged (parent context, defaults to None)

## Prompt and CLI integration

Delegation guidance is injected from `src/kiro_crew/config/prompt.md`; no dedicated
`skills/subagent/SKILL.md` ships.

A child's turn-end contract asks for a closing text alone. The quiet end,
`nothing_to_do`, is one of the person-only lines below: no sub-agent runner reads it, so
a child that ended on it would hand its parent no result.

A child renders the same file, minus the lines only a chat with a person can use.
Each sits in a `{{PERSON_CHAT_BEGIN}}` span that `sections.person_chat_section`
drops for a `subagent:` key that no dashboard tab shows (a workflow's result tab
runs a person's turns on its sub-agent's key and keeps them): the diff rule and the
fence rule beside it, the image-thumbnail line, the `[OPTIONS: …]` paragraph, the
`find_ui`, `propose_change` and `propose_hook` lines, `set_project` and
`reset_conversation`, the agent-config and sandbox-config bullets, the monitoring
paragraph and the AWS access route. Its `[CRITICAL RULES]` forbid the `[OPTIONS: …]`
marker, carry the fence rule, and have it name each changed file without its diff:
the parent receives the head of the child's text (`agent.completion_keep`), so diffs
ahead of the report push the report out. `guide_start` and the card tools refuse it,
no monitor loop can be armed on its key, and `directive_origin` refuses the two
directives. `find_ui` and `search_docs` still answer it where the guide server is
mounted, and that server's instructions carry the look-it-up-first rule; KAS mounts no
guide server for a child (`SUBAGENT_REFUSED_SERVERS`), because the two read-only tools
are not worth its memory per run. Its first message carries its own AWS line
(`aws_access.subagent_line`), which names the same `aws_access` route.

In place of those routes it renders the `{{AGENT_READER_BEGIN}}` span, which no session
a person reads gets: name a missing MCP server, setting or hook in the result, never
hand-edit Kiro Crew's own config files, read a read-only error on them as the
sandbox's limit, and wait with `wait` inside the turn. A child whose session states
background jobs on (a `spawn_run` run that reads its own jobs) watches an outside
system with a job started with `start_in_background: true` that loops its check, and
keeps `wait` for a state no command can check
(`sections.JOBS_RUN_AGENT_READER_WAIT_SENTENCE`); the run waits for the job.

The Slack thread-visibility bullet goes too
(`sections.slack_section`): only a dashboard tab that shows a `subagent:` key can be
linked to a Slack thread, and that tab keeps the bullet, while Slack's Resume can bind
any other listed session to one. A workflow step renders the child's contract too
([context management § 3](../../architecture/context-management.md#3-sub-agent-sessions-spawn_run)).
A child whose spawn named no registered agent (`turn_session.takes_focused_prefix`)
also leaves out the `{{SUBAGENTS_BEGIN}}` span (`sections.subagent_section(forbidden=True)`):
the spawn, `task_run`, `workflow_run` and `session_create` guidance, because its
`_SYSTEM_PREFIX` says to create no agents unless the task asks for them. A task that does ask
reaches the tool by its own description (`spawn_sub_agents` on KAS and Claude Code,
`spawn_run` elsewhere). A named child keeps the span (`test/test_subagent_spawn_span.py`). On
Claude Code a named child is told to wait for the helpers it starts with `Agent`, which its
turn's end would stop, and any other child that it has no `Agent` and starts helpers with
`spawn_sub_agents`
([claude-code-provider](claude-code-provider.md#the-built-ins-a-sub-agent-run-leaves-out)). The
trailing-space rule, the turn-end contract, `learn_add`, the
destructive-AWS ban and every untrusted-data rule stay;
`test/test_subagent_contract_diet.py` pins both lists.

A child that loses that span also gets no skill index row for the packaged skills whose
procedure starts agents or sessions (`agent_spec._AGENT_STARTING_SKILLS`). Search, list,
read and `$key` still reach them, and a named child keeps every row.

### CLI: `kirocrew spawn run "task"`

Posts to the dashboard API on the configured `--port`. By default it waits until
the run finishes and prints the result: each status read asks the gateway to hold
it until the run ends (`GET /api/spawn/{id}?wait_secs=2`, the read
`spawn_sub_agents` waits on), and a read answered sooner with the run not done
(it is queued, or the gateway did not hold) is repeated 2s after it was sent.
`--async` returns immediately with the subagent ID. `--crew NAME` runs the task as that crew member (its memory store and
template) and `--agent NAME` under that agent template; they are sent as the same
`crew` / `agent` request fields `spawn_run` uses, so an unknown name is refused by
the gateway (`unknown_member`, `agent_not_found`) and the CLI exits 1 rather than
running the default. `--model ID` is sent as `spawn_run`'s `model` field: the
gateway judges it on shape only, it outranks the member's and the template's pin,
and it is never routed (`subagent_parts/model_choice.py` skips tier routing for
any run that names a model). A name or model that sanitizes to empty (only
whitespace or hidden characters) is refused before any request.
`kirocrew spawn list` lists the runs the CLI may control. It sends no session
key, so the gateway returns only runs no session started (`_run_belongs_to_caller`),
such as the CLI's own and an app's: a run a chat or another session started is
not listed. An empty list prints `No subagents started from the CLI. ...`,
which points to the dashboard. A finished run's icon comes from its
`outcome`, never from whether `error` is empty: `completed` shows ✅, `stopped`
shows ⏹ with `(stopped)`, and `failed` or any other value shows ❌ with
`(failed: <error>)`, the error confined to one terminal line. Only a row with
neither `outcome` nor `error`, from a gateway that sends no `outcome`, also
shows ✅.

### MCP Tool: `spawn_run`

Exposed via `kirocrew-core` MCP server. Always fire-and-forget — results
are delivered back to the calling session via completion event injection.

**Single task** (bulk output the parent should not hold):
```python
spawn_run(task="grep the 2 GB build log for the first traceback")
```

**Batch parallel:**
```python
spawn_run(tasks=["search docs for X", "check pipeline status", "review CR-123"])
```

A call that gives both `task` and `tasks` is refused before anything starts: a batch
reads `tasks` alone, so shared instructions in `task` would reach no subagent. An
empty `task` beside `tasks`, or an empty `tasks` beside `task`, counts as not given.

`tasks` and `agents` each hold at most `SPAWN_BATCH_MEMBERS_MAX` (128) members,
the one bound `spawn_sub_agents.agents` shares, refused by the schema before any
deferred state is built: a parked step retains its member list until submission
finishes, so the count is bounded where it is retained, and the one spawn POST
per deferred step is what bounds the work. Retained error, queued-reason and
transport-error lines are bounded by `_SA_ERROR_MAX_CHARS`.
All tasks are submitted in one call; admission, staggering, and the concurrency
cap decide when each starts. Submission uses `_SpawnRunStep` deferred pool
steps, one task per step without holding the shared MCP worker; the usual
stable-ID receipt returns when the last member is handled. A call cancelled or
abandoned after its first POST reports each task it never posted to
`/api/spawn/lost` exactly once (`_close_unsubmitted`, from both `cancel()` and
`abandon()`), so the wave reaches its `batch_total` and the digest releases the
accepted children's results without waiting for the stuck-wave sweep; before
the first POST the gateway holds no wave for the batch and nothing is reported.
Results arrive as `[Subagent completion event]` messages in the session,
processed by the LLM automatically.

The startup memory floor uses native Windows/macOS readings and Linux cgroup
headroom. Fresh stream progress can earn a bounded extra execution slot without
waiting for a whole long task to finish; see [adaptive-concurrency.md](adaptive-concurrency.md).

**Delegation policy.** The agent sizes each request before it starts: it counts
the parts that can run at the same time (none needs another's result or writes the
same file, and each is long: about ten tool calls, or hundreds of lines to write), and
looks at the files, the issue or the failing run when the request does not show them.
Shorter parts are joined. With fewer than two such parts the work stays in one piece;
two or more start together, one sub-agent or worker per part, as many as the host has
room for. The length is part of the rule because a helper is not free: it needs 15 to
35 seconds and about one credit before it is of use. One agent wrote five one-page
incident reviews in 55 seconds; split five ways the same job took 106 and cost four
times as much. It is counted in tool calls because a model that is asked for minutes
answers with a person's. That rule is one paragraph right
above every request (`context_assembly.sizing.SIZE_FIRST_GUIDANCE`), for each kind of
session: a chat and a worker hand the parts to sub-agents, a conductor and a Bot to
workers. A session with sub-agents keeps one part and does it while they run: it
would only wait for them, and its own part needs no start and no check. Two long
parts are therefore one sub-agent and the session itself. Where the reply is the whole
result, the turn carries `SIZE_FIRST_UNATTENDED`: it gives out every part, with the
sub-agent tool that waits, so the results are in the same turn. That is a run no person
reads (a cron job, a webhook, a task or workflow step) and a chat that runs one API turn
(`remote_turn.is_one_turn`). The paragraph names no tool, because the tool that waits has
another name in a chat on the engine's own sub-agents.

`context_assembly/sizing.size_rule` picks the paragraph, and gives none to:

- a turn that can hand nothing out: a run told not to create agents, a sub-agent at the
  nesting cap, a heartbeat check, the task planner, a job's turn on its sub-agents'
  results, an agent with no tool for it (`_agent_hands_out`), a turn on the owner's
  remote credential and a Dashboard card's turn. An agent of the user's own is read from
  its spec. A conductor has no sub-agent tool that waits, so a conductor no person reads
  gets none either;
- a turn whose reply is the whole result while a sub-agent it asks for would need a
  person's yes. Nobody is there, and the whole turn would wait for the card.
  `admission/start_rungs.starts_unasked` answers from the rungs of the spawn flow above,
  before the prompt is built. A job counts by its stored record (`run_mode.will_trust`),
  because its run registers its mode only after that. So with default settings a webhook,
  a sub-agent, an API turn and a job on Normal carry no paragraph; a job on Trust, YOLO
  and `hooks.auto_approve_subagent_spawn` bring it.

With a decision model on, a clear size estimate stands on the line below it
([decisions](decisions.md), section 19).

Focused work stays in the parent by default; one task
is faster done there. The prompts license a spawn for two or more long independent
parts (the parent keeps one), bulk output the parent only needs distilled, an independent review or
reproduction whose result would be wrong if it saw this session's context, an
explicit user request, or a different agent/model/crew. This is prompt guidance only: no runtime gate
refuses a one-task call. Both spawn tools write one allowed-only SEL record,
`operation="spawn.solo"` (`source` `spawn_run` or `spawn_sub_agents`), for a
one-task call, so the one-task rate stays measurable; a one-task call beside a part
the parent does itself counts there too. A runtime gate could check
only the shape of a stated reason, not its value. The `solo_reason` /
`solo_details` fields are accepted by validation and ignored, so skills and
workflows that send them are not refused as unknown fields. New spawns never set
the run record's `delegation` field; a persisted record that carries one keeps
it, and a retry or continuation inherits it.

**Parent work and event delivery.** `POST /api/spawn` returns
`parent_work_supported=true` only for a parent resolved to a dashboard-owned
slot (including linked channels). `spawn_run` then tells the parent to go on with
its own ready work that no child has, for as long as there is any, and then to
yield the turn. A completion that arrives meanwhile waits for the running turn to end
and enters the slot's queue after `INJECTION_TIMEOUT` (15 minutes by default); only
then does a `wait` in that turn end for it. So the parent reads a child's result, a
failure too, once its own work is done.
This is model guidance, not a runtime timer. Without that receipt, or
without useful parent work, yield immediately. Channel-only, nested and
background callers retain the immediate-yield boundary. `spawn_continue` also retains its
immediate-yield guidance. Do not duplicate delegated work or poll to stay busy.
A nested (`subagent:`) caller is the exception to both: its children's
completions ring the bell only and nothing resumes it after its turn ends, so
neither receipt tells it to end its turn. The `spawn_run` receipt says
it is for parallel work alongside the caller's own and that `spawn_sub_agents`
collects a child's result in the same turn; it does not tell the caller to
poll, because a `spawn_run` parent keeps its slot. `spawn_run`'s description says
the same before a child is started, so the work is not done twice. The
`spawn_continue` receipt names `spawn_status` for the continued run, since
`spawn_sub_agents` cannot wait on one.

`POST /api/spawn` answers `{id, task, status, parent_work_supported}`. `status` is
`spawned`, or `queued` with `reason` and `reason_detail` when the gate deferred or held
the row (`DEFERRED_QUEUED_REASONS`); a row waiting only for a slot or the stagger tick
keeps `spawned`. Optional keys are `effort_dropped` / `effort_applied` / `effort_pending` for a
`reasoning_effort` request, `backend` and `failover_from` for a named backend,
`runtime_note` when a pin takes the shared runtime away, `light` and `warning` for a
`light` spawn, `conversation` for a `keep` spawn, and `forecast` (the agent budget's
`AgentBudget.forecast` for that many lean starts, a forecast and not a grant) only on a
request that sent `forecast_n`, with the runtime fabric on: `spawn_run` and `spawn_sub_agents` send it, the wave's
size, on a wave of two or more's first request only, and print the forecast once in
their reply, so the route keeps no state between requests. Refusals carry a
`code`: `400 invalid_target_member` (conflicting `target_member` and `crew`),
`400 spawn_rejected` (an app token that names no `agent`; a named agent that is not the
app's own is the manager's rejection below, because the route hands it the app),
`404 unknown_member` (also a Bot's own named by a caller with an app claim),
`400 model_unavailable` (a provider-qualified model the backend does not take or
advertise), `409 memory_unavailable` (the originating session's memory mode cannot
be read), `409 stopped_before_start` with `counted: true` (accepted, then stopped
before its claim), `409 member_identity_unavailable` (also a parent session that is a Bot's, named by such
a caller, and one that is not the app's own, named by an app token; crew-mode.md,
"An app's session never runs as a Bot"), `429` with `counted: true` at
capacity, and `400` with the rejection's `code` and `counted: true` for a spawn rejected
inside the manager.

| Owner | Enforced behavior and evidence |
|---|---|
| `dashboard/handlers/messaging.py::parent_work_supported`, `dashboard/messaging_api/spawn.py::api_spawn` | Resolves the actual parent slot and reports delivery capability in the receipt. |
| `subagent_manager/admission`, `subagent_persistence.py` | Existing capacity/queue/depth/cleanup rules remain authoritative; delegation metadata follows the run. |
| `slack/gateway_runtime/subagent_injection.py::_route_subagent_to_tab` | Busy dashboard turns are awaited through `asyncio.shield`, then completion is queued and an idle tab drains it; the parent edit is not interrupted. While a completion is being handed to the tab (`_subagent_deliveries_inflight`) or waits in its queue, `_start_next_queued_turn` keeps holding user messages as it does for a running child, so the last result reaches its turn before a message held for the children and the batch's synthesis stays armed; a delivery that starts no turn drains the idle tab once on its way out. Delivery retention starts on consumption. The drain hands the route the started turn's consumption cell beside its id (`_STARTED_TURN_CONSUMPTION`), the same cell `_arm_queued_delivery_settlement` reads for the `delivered` tombstone, and the route reads it when that turn ends: a turn that ends with an exception reports the run undelivered (`notify_injection_failed`, reason redacted) only while the cell does not read consumed. Once the model consumed the announce, a later failure (the turn ceiling, a crash) is the parent turn's own and its own card shows it; a cancelled turn reports nothing; a turn the drain wired no consumption hook for (a row that owes no delivery) has no cell and reports every failure. |

The existing full-batch barrier remains: collect all terminal outcomes before
new dispatch. A failed/cancelled child is terminal for the barrier, not a
successful task. Parent verifies artifacts and actual execution evidence,
revalidates stale results against new instructions, and checks side effects
before retrying. Dispatch, yielding and a child's success claim are not final
task completion. The default prompt carries this policy. Conductor skills retain
their explicitly selected coordination role; this policy does not convert them
into implementation workers.

Parameters:
- `task` (str): single task description. A brief (`task`, each `tasks[].task`, `spawn_continue`'s `task`, `spawn_steer`'s `message`, each `spawn_sub_agents` `agents[].prompt`) is held to `MAX_LONG_STRING`, the task-spec bound, and the tool list advertises it as that field's `maxLength` and names it in the description, so the model knows the limit before it writes.
- `tasks` (list[str | dict]): multiple tasks for parallel execution, dispatched as one wave (one `batch_id`, one completion digest). An entry is a prompt string, or an object `{task: str, model?: str, reasoning_effort?: str, backend?: str, label?: str, light?: bool}` validated by `SPAWN_RUN_TASK_ITEM_SCHEMA` (unknown keys refused, each field under the same rule as its top-level counterpart; errors name the path, e.g. `tasks[0].cwd`). An object's non-empty field overrides the call's batch-wide value for that task only, so the same prompt can run on two models and be reviewed together. A per-task template stays in `agents`. Every other parameter (`max_turns`, `cwd`, `keep`, `crew`, `target_member`, `include_*`) stays batch-wide; it can join the object form later without another shape change. Effort verdict lines name each task's own level.
- `cwd` (str, optional): absolute path to launch subagent in. Must be under a configured `subagent_cwd_allowed_roots` entry (default: `~/workspace`, `~/workspaces`, `~/workplace`, `~/workplaces`). Validated via realpath + prefix match. Pool skipped when cwd is set. These roots are a least-privilege allowlist and are never widened automatically: a persisted list whose roots all fail to exist on the host rejects every cwd, and the operator must edit `agent.subagent_cwd_allowed_roots` (or delete the key to take the shipped default). Neither the loader nor the guard stats the configured roots. A config file that does not parse loads as defaults, so every cwd gate and the spawn tools' `cwd` hint take the list through `subagent_backend_guards.allowed_cwd_roots(config)`: such a load (`config.unparsed.read_as_defaults`) answers `[]`, so the shipped roots never stand in for an owner's list during a tear, and no `cwd` override is admitted until the file parses again.
- `isolate` (str, optional): `"worktree"` gives each task of the call its own git worktree of the repository `cwd` is in, batch-wide like `cwd`; needs `cwd`. Not on `spawn_sub_agents` and not in the `tasks[]` object form. A task without it runs exactly as before. See *Isolated runs: a worktree of their own* below.
- `max_turns` (int, optional, 0 or more, no upper bound): override tool-call budget for this spawn (0 or omitted: no limit). `spawn_continue.max_turns` takes the same range. The tool list serves the range as `minimum`/`maximum` read from the same constants as the `FieldSpec`, and `test/test_spawn_schema_hints.py` pins every integer field of every served spawn tool to its `FieldSpec` bounds
- `agent` (str, optional): one agent template applied to every task.
- `agents` (list[str], optional): per-task agent templates; length must match `tasks`.
- `crew` (str, optional): target Crew Member whose memory and provider template apply to every task. Any existing member can be named; its `triggers` only decide automatic routing (`select_crew` / `route_crew`), not whether it can be named here. An unknown name is refused with `unknown_member`.
- `target_member` (str, optional): explicit Crew Member selector; it must not conflict with `crew`.
- `model` (str, optional): batch-wide model override. A non-empty effective model pin shares the parent's runtime only where that runtime can put one session on it ([Session sharing](#session-sharing-shared-acpruntime)); everywhere else it takes a dedicated process.
- `keep` (bool, optional): request guaranteed resumability on a dedicated process and extend retention; ordinary runs remain continuable best-effort during their result-retention window.
- `light` (bool, optional): marks a helper job (search, lookup, run-and-report, summarize). While `agent.subagent_light_tier` is on, `/api/spawn` fills a model and effort the call and its `task_kind` role pin (`subagent_<kind>`) both left unset from the `agent.role_models.subagent_light` / `agent.role_efforts.subagent_light` pins. Precedence is per field: the call's own value, then the kind's role pin, then the light role pin. The model pin applies only where the run starts on the gateway default backend, resolved from the admitted execution, and a run that names its own `agent`, `crew` or `backend` ignores the flag. A flag that cannot apply is reported as a warning and never refuses the spawn; with the setting off it is ignored silently. Batch-wide; a `tasks[]` object's own value wins for its task. While `agent.subagent_light_lean_context` is also on, such a run starts with `include_memory` and `include_lessons` false unless the body names that one `true`; the `spawn_run` tool forwards a named `true` only for a light run.
- `silent` (bool, optional): drops only the run's completion notifications (the bell note; under a cron also the channel post of the cron's reply); delivery and injection are unchanged. A spawn whose parent is a silent cron job or a silent sub-agent is silent whatever this says.
- `reasoning_effort` (str, optional): per-call reasoning-effort override (`low`/`medium`/`high`/`xhigh`/`max`), batch-wide like `model`. Precedence: per-call value → `agent.role_efforts['subagent_<kind>']` for a named `task_kind` → `agent.role_efforts['subagent']` pin → provider default; `""`/absent changes nothing. Like an effort role pin, a non-empty value forces the dedicated-process path (the parent's shared runtime cannot switch effort per session), so a wide fan-out pays a full process per subagent. A level that process would drop (`_dedicated_start_drops_effort`: the `effort_dropped` verdict below, judged on the backend the run's own process would start on, `subagent_start_backend`) forces nothing: the run starts where it would without the level, and keeps it as requested in its record and receipts. Carried through the stagger queue and the retry endpoint like the context-group flags. Inherited by a continuation (`spawn_continue`, a `spawn_steer` follow-up): a continuation is another turn of the same run, so it keeps the model the caller pinned at spawn (`SubagentInfo.model`; a model the run took from `agent.role_models['subagent']` or a `model.route` tier is not a pin and resolves again) and the run's effort. Effort follows the model, as in [rfc-worker-model-inheritance](../../request-for-change/rfc-worker-model-inheritance.md) rule 4: when `spawn_continue` names a model, the run's effort is not carried and the effort resolves for that model (role pin, else default). After a gateway restart both come from the run's `state.json`: `pinned_model` and `reasoning_effort`; a record written before they were recorded has neither and requests neither. When the requested effort cannot take effect, the gateway says so: `/api/spawn` resolves the model the factory's effort gate will see (per-call value, else `agent.role_models['subagent_<kind>']` for a named `task_kind`, else the subagent role pin, else the selected member's own model pin, the provider template's pin, and the global fallback) and returns an `effort_dropped` reason on the success response, which the tool renders as one attributed line per distinct verdict — subagents sharing an identical verdict (the usual case, since the value is batch-wide) are collapsed into a single line naming all of them, while differing verdicts keep their own attributed lines. When the effort WILL apply, the response instead carries an `effort_applied` note naming the resolved model and the family-specific settings key (`reasoning` for GPT, `output_config` for Claude) it is delivered under, rendered the same way — so both outcomes of a requested effort are visible in the tool result. When nothing is pinned (the model resolves to `auto`), no model can be named at accept time on any backend: the factory carries the level unkeyed and the provider binds it at start to the model the backend reports serving (`AcpProvider._bind_unbound_effort`), and an unpinned kiro-cli serves its own `chat.defaultModel` when one is set and `auto` only when none is. So the response carries neither verdict but a third field, `effort_pending`, saying the level is bound at start and applied only if that model takes effort; the tool renders it as a neutral `ℹ` line with no `✓` and neither verdict word, and the provider logs the level as not applied when the served model takes none. For a requested effort whose selection resolves, exactly one of `effort_dropped`, `effort_applied` and `effort_pending` is set. A per-spawn `backend` keeps its own rules above that: one with no effort channel still reports the drop, one that takes the level as a launch argument its CLI knows (Strands, `launch_effort_supported`) reports `effort_applied` naming that argument (`strands → --effort high`) whatever the model, and one that advertises its own levels still carries none of the three. A role-pinned effort that will be dropped (no per-call effort involved) still surfaces in the gateway log at warning level, since the tool caller never asked for it — that warning is emitted by the provider factory's effort gate itself (`config/loader.py`), the single authority that drops the level, so one log line covers every surface that funnels through it (spawn, dashboard slot, cron) and cannot drift from the decision it reports on. A run that shares its parent's runtime because of that drop never reaches the factory, so the run logs the same warning once its shared session has started. The provider factory remains the single dropping authority; the report never rejects a spawn, and the sharing plan reads it only to let such a run share. A `tasks[]` object entry may override it for one task (see `tasks` above).
- `backend` (str, optional): the agent harness the run starts on, spelled as a governance rule spells it (`kiro`, `claude`, `codex`, ...), batch-wide like `model`; a `tasks[]` object entry may override it for one task. `/api/spawn` maps the name to the backend id (`kiro` → `""`) and refuses one this gateway cannot start -- unknown, not in `selectable_backend_values()`, or reported `missing` (or `restart_required`: installed after the gateway cached its absence) by `backend_install.probe_backend` (run off-loop; an `unknown` probe does not block) -- with 400 `unknown_backend`, `backend_not_installed` plus the `install_command` (or the `install_instructions` text of a harness no one command installs), or `backend_restart_required` and the names that can start, before the manager counts it, rather than letting the factory degrade it to Kiro. The id rides `SubagentInfo.backend` (`None` = the gateway default) through the stagger queue, the run record (`state.json` `backend`), the retry endpoint and `spawn_continue`, which inherits it from the live record or `state.json` because the conversation lives on that harness. A value rules out the shared runtime (the parent's process, on the parent's backend) and reaches the provider factory as `backend_override`, the first tier of `members.select_provider_backend` (override → member-DM route → configured default); the allocator skips the warm pool for it (`pool_decision = "bypass_backend_override"`), since a pooled child runs the default backend.

  Spawn-time failover (opt-in, off by default; design: [rfc-acp-backend-failover](../../request-for-change/rfc-acp-backend-failover.md)) sits in front of this refusal. A backend is swapped only when BOTH hold: the operator set `agent.acp_failover.enabled`, AND the refusal's code is one of the block's `triggers`. At spawn time those are `backend_not_installed` and `backend_restart_required` (`acp_failover.SPAWN_TRIGGERS`); the run-time ones, `usage_limit` and `auth`, are below. A transient kind such as `throttle` is refused because it is the same-backend retry ladder's job, and an omitted `triggers` means all four (`acp_failover.FAILOVER_TRIGGERS`). When both hold and the requested name is in `chain`, `/api/spawn` walks the chain one hop at a time with the pure `acp_failover.next_failover_backend`: by index, never revisiting a member, at most `len(chain)` hops. Chain names are config spelling, read through `backend_from_stored` (`"kiro"` is Kiro). The first member that is in this spawn's fresh, governance-narrowed probe starts the run, so a member a ceiling has denied since the block was written is never probed or tried. An exhausted chain returns the SAME typed refusal, naming the members the walk tried in its `error` and in `failover_chain` (never the requested backend, and an empty list when nothing was tried, such as when the requested backend is the chain's last member); a disabled or invalid block, and an unknown backend name, never fail over. So a spawn never silently lands on Kiro unless `kiro` is a named member. Every hop is reported, because it moves the prompt and its context to another vendor's account and bill: the receipt carries `backend` (the name the run starts on) and `failover_from` (the name the caller asked for), `spawn_run` prints a line naming both, and `SubagentInfo.failover_from` keeps it on the run, where `spawn_status` and `spawn_list` show it. `SubagentInfo.backend` is the backend that ran, which is what a continuation, retry or reset reads, so a successor never re-runs the chain. Loading never raises on the block: `config.sections_agent_fields.normalize_acp_failover` drops a chain member the live selectable set excludes (an enterprise ceiling can narrow it after the block was written) and loads an invalid block as off, logging either. `config.json` keeps what the operator wrote, because `acp_failover` is one of `loader_builders._HARNESS_CHOICE_KEYS`, which a full-document save writes back from disk. The hard refusal is on the write path: `kirocrew config set agent.acp_failover` runs `sections_agent_fields.validate_acp_failover`, and the dashboard PATCH does not accept the key at all. Failover is a SELECTION layer only: it chooses a value the existing construction gate already validates, adds no second gate, and widens no governance.

  Run-time failover (RFC Phase 2) moves a run whose FIRST request the vendor refused. `run_lifecycle._run_impl`'s exception arm asks `acp_failover_chain.runtime_hop_verdict`, which reads the refusal's raw-frame tags (`usage_limit` for a spent allowance; any refusal `llm_helpers.acp_error_needs_sign_in` reads as a sign-in, the harness signed out at session start included, for `auth`) and answers with the trigger only when ALL hold: the run named its backend (`SubagentInfo.backend` is not `None`, as at spawn time; a run on the gateway default never moves), the attempt produced nothing (no turn, text, tool call or result, so a replay cannot repeat or duplicate work), it is not a continuation (`conversation_key`), it pins no model, neither per call (`model`) nor through `agent.role_models.subagent` (the effective `requested_model`), and was not routed to one (a model id belongs to one backend's catalogue; `auto` is fine), no stop, reap or shutdown is in flight, and an enabled block lists the trigger with a chain member after this backend. Otherwise the run ends exactly as before. On a yes the run is handed to `_schedule_cancel_recovery(reason="backend_failover")`, which, like the first-turn `context_overflow` respawn, waits for the refused attempt's teardown and forgets that attempt's session id (the next backend must never `session/load` it). A sign-in refusal at session start leaves no id; the hop then goes on only when the run's key has no mapping at all, and any mapped id fails closed. It then calls `acp_failover_chain.take_runtime_hop`: a fresh off-loop probe of the selectable backends, the same chain walk as at spawn time (`failover_successor`, LTS rules included), `SubagentInfo.backend` set to the member that can start, `failover_from` kept at the backend the caller first asked for, with `state.json` `backend` rewritten FIRST through the run's own off-loop writer, so a continuation after a restart resumes on the harness that holds the conversation; a write that does not land ends the recovery with the failure below instead of starting an unrecorded hop. Availability is `acp_failover_chain.can_start`, the same rule `/api/spawn` applies to its probe. The respawn then waits for a slot and starts on that backend. Each hop moves forward along the chain, so a run moves at most `len(chain) - 1` times. When no later member can start, the run fails with the refused attempt's own error plus `(agent.acp_failover could not start the run on another backend)` (`subagent_manager/recovery_reasons.recovery_failed`). The hop is logged at warning level and shown by `spawn_status` and `spawn_list` through `failover_from`, as a spawn-time hop is.
- `label` (str, optional): a short display name for the task, shown in place of the task text in the dashboard's task box (the subagent progress bar) and on the task's line in the tool's own result. Display only: the subagent receives the task text unchanged and nothing routes on the value. `spawn_label.normalize_spawn_label` holds it to one line of at most 80 characters (control characters become spaces, whitespace runs collapse, a longer value is cut), and `SubagentInfo` applies the same rule on construction, so a value reaching `/api/spawn` from another caller is bounded too. Batch-wide; a `tasks[]` object entry may set its own. A labelled row in the task box shows the start of the task text, muted, after the label, and keeps the whole task as its hover title. Label every member of a wave or none, so its rows read alike. Carried on `SubagentInfo.label` through the stagger queue and task-store recovery, and on the `subagent_spawn`, `subagent_done` and reconnect-snapshot frames (redacted like `task`). Absent means the task text names the row, as before.
- `include_memory` / `include_lessons` / `include_project` (bool, optional, default `true`): which switchable context groups the subagent inherits, applied to every task in a batch spawn. All-on is byte-identical to the injection a normal session gets, so a caller that omits them changes nothing. An unset `include_memory` from the `spawn_run` / `spawn_sub_agents` tools follows `agent.subagent_memory` (`full` default, `shadow`, `withhold`): the tool sends `memory_default: true`, and `/api/spawn` sets `include_memory` false under `withhold` or `memory_shadow` on the run under `shadow`, whose first turn logs each memory block's size (`inclusion.log_memory_shadow`). A person's spawn and a `crew` / `target_member` delegation never carry the marker. `include_memory=false` drops preferences, projects, daily history, semantic and episodic memory, and prior-session provenance — the normal choice for fan-out whose task text is self-contained. On the claude backend it also turns Claude Code's own auto-memory off for the run's session ([claude-code-provider](claude-code-provider.md), *An incognito or temporary chat*). `include_lessons=false` additionally drops the user's learned corrections and profile, so keep it on for any subagent that writes code, edits files, or runs git. `include_project=false` drops the docs pointer and the project-directory line. It also drops the injected steering block, but ONLY on the Claude Code backend: on the ACP/kiro backend `kiro-cli --agent` loads the agent's `resources` (including steering globs) itself, which Kiro Crew cannot suppress from here, so steering still reaches an ACP sub-agent regardless of this flag. The conduct group — critical output-format rules, date, agent identity, runtime, workspace identity, and the skills index — is never switchable, because a subagent without it cannot discover its own capabilities or format what it reports back. A subagent is told by name which groups were withheld (`[CONTEXT SCOPE]`) so it reports the gap rather than guessing. Resolved once at spawn, carried through the capacity-queue round-trip and `POST /api/spawn/{id}/retry` like `approval_mode`/`silent`/`keep`. `spawn_continue` does not take the flags but does **inherit** them from the run it continues: a continuation rebuilds session context (`get_or_create` reports `is_new=True` even when it restores the session via `session/load`), so without inheritance a scoped-down run would regain a group on its follow-up turn. See `memory-skills-hooks.md` § Switchable context groups for the section-by-section mapping.
- `shared_brief` (str, optional): what every sub-agent of the call must know, written once. Each task is sent as its own text, then the line `[Every sub-agent of this batch was also told]`, then the brief (`wave.member_text`). The task's own text comes first because every place that names a run by the start of its task would otherwise show the same words for each sibling; the receipt shows the own text alone. The gateway receives whole task texts and knows nothing of the field. The calling model writes every word of a task at its own speed, so text repeated in each sibling's task delays all of them. A task that passes the bound together with the brief is refused alone and never posted; its siblings start with their own agents and overrides. The receipt names it by its place in the call, a blank entry counted too, with the limit, its length and how much to trim. It leaves the call before the batch is counted, so no wave waits for it and no completion event repeats the refusal. When no task is left, the call posts nothing and its reply is the error. Pinned by `test_spawn_shared_brief.py`.

Effort receipts retain the runner's selection namespace. An explicit `agent`,
including a template already resolved from `crew`, uses an empty crew claim;
implicit inheritance uses `SessionManager.get_agent_selection()` rather than the
parent's raw agent string. A member keeps its canonical claim and resolves the
bound provider template's model when its own model is unpinned. An absent parent
keeps the default template. If selection or model resolution is unavailable,
both optional receipt fields are omitted; this is distinct from a successfully
resolved `auto`, which reports `effort_pending`. Receipt lookup runs off the event
loop after the live selection snapshot, never prepares capabilities, and never
changes submission, allocation, governance, or the captured memory binding.

Response semantics:
- An ID means the submission was accepted. Running and queued work return the same stable agent ID; capacity or stagger queueing preserves that ID when the row drains. Treat it as an identifier, not a result path.
- An explicit HTTP error response means the submission was rejected and is reported as `failed to start`; rejected work is never described as queued.
- A transport failure has unknown acceptance status because the gateway may have accepted the work before the response failed. The response warns against automatic retries and directs callers to wait and recheck `spawn_list` or completion events first. An empty immediate `spawn_list` result is inconclusive: accepted spawns that have not started are listed as `[queued]`, but a submission still in flight is not listed yet. A `spawn_list` read that itself fails (a timeout, a refused connection, an HTTP error) is not an empty result: it says `Error: <reason>` where the empty-list line would be, as `spawn_status` does, and the available agents, read from disk, still follow. If the request was truly lost, accepted siblings may remain held until the `_WAVE_STUCK_SECS` backstop (1800s / 30 minutes) reconciles the wave.
- If every submission is explicitly rejected (with no transport uncertainty), the response states that none of the requested subagents were started and does not promise completion events or suggest polling.
- For a partial batch, accepted IDs remain paired with their tasks, rejected tasks appear in a separate failure section, and completion guidance applies only to accepted submissions.

#### Isolated runs: a worktree of their own

`spawn_run(isolate="worktree", cwd=...)` gives each task a git worktree of its
own, so parallel workers on one repository never edit, commit or switch
branches in each other's tree (decision:
[2026-11-13](../../decisions/2026-11-13-an-isolated-spawn-run-worker-gets-a-detached-worktree-beside-the-repository.md)).
The git work is `crewmate_worktree.make_run_worktree` / `remove_run_worktree`;
the run side is `subagent_worktree.py`.

| Step | Rule |
|---|---|
| Shape | One optional top-level `isolate` on `spawn_run` (advertised schema `enum: ["worktree"]`; `SPAWN_RUN_SCHEMA` checks the shape only). `mcp_tools/spawn.py` sends it in each `/api/spawn` body next to `cwd`; `messaging_api/spawn.py` passes it to admission only when set, so a spawn without it is unchanged. |
| Admission | The synchronous gate (`spawn_impl`) runs no git. It refuses, as a counted rejection like a bad `cwd` (SEL `rejected_invalid_isolate`), only `isolate` with any value but `"worktree"` and `isolate` without a `cwd`; the `cwd` gate then runs as for any `cwd`. `isolate` rides `queue_params`, so a queued row drained later still gets its worktree. |
| Run start | `run_turn._run_inner_impl` makes the worktree once, off the loop (`asyncio.to_thread`), after the run is claimed and before its session, and swaps `info.cwd` for it (the same subfolder the `cwd` named, `_mapped_cwd`). The provider, the session record's `cwd` and so every `spawn_continue` therefore run there, and it passes `validate_cwd` as any `cwd` does, at the start and on each continuation, with no allowlist exception. A recovery attempt of the same run reuses the worktree git registers at that exact place and keeps its recorded base, except one git still locks with its own `initializing` reason: an add killed partway through the checkout (a SIGKILL of the gateway's process group, a power loss) leaves that lock on a partial tree, so the attempt fails as "from a worktree add that did not finish", as a Bot's `ensure` refuses it, and never hands the worker that tree. A lock with any other reason is someone's own and the tree is reused. A run with no record yet is recorded as not made (see Record) just before `git worktree add` starts (`make_run_worktree`'s `pre_add`, after every refusal check), so such a killed add's tree is removed at the run's prune (see Removal). A refusal here fails that already admitted run with the plain reason, leaving nothing half-made (a failed `worktree add` is unwound with no folder, registration or ref left). |
| Where | Detached at the HEAD commit of the checkout `cwd` is in, resolved to a sha; no branch. Uncommitted changes there are not carried over. At `<parent of the repository's main checkout>/<repo name>-wt-<run id>` (the dashboard follow-up worktree's `<repo>-wt-<slug>` shape), allowed only when that folder is under an allowed root of `agent.subagent_cwd_allowed_roots`: the longest root that equals or contains the repository's parent, by `validate_cwd`'s own test (`path_within` on realpaths with the Windows extended-length prefix stripped, never case-folded). The folder is made by a no-follow descriptor walk anchored at that root (`_claim_folder`). |
| Refusals | No `cwd`; a value but `"worktree"`; a `cwd` in no git repository (or a bare one); a repository the edition works in place (`AgentRuntime.works_in_place`; unlike a Bot's `ensure`, which silently gives no worktree, an asked-for isolation is refused rather than dropped); a repository the edition lays out per worker (`AgentRuntime.worker_worktree_subpath` answers a layout: its build needs that layout, which a folder beside the checkout lacks); a repository that configures a checkout filter; a repository with no parent folder; no allowed root beside it ("the folder beside <repo> is not under subagent_cwd_allowed_roots"; an empty allowlist is refused earlier by the `cwd` gate); the place taken by anything that is not this run's registered worktree; no HEAD; a folder on the way that cannot be opened ("cannot open <folder> to make the worktree": an ancestor one can enter but not list passes `validate_cwd` and is refused here, an accepted residual). At run start the run also fails, with its reason, when git cannot list the repository's worktrees, the worktree registered at the place is one git still locks `initializing` (see Run start), the folder cannot be made, `git worktree add` fails (unwound as above), the not-made record cannot be written (before the add runs, the folder it made removed), the made folder fails `validate_cwd`, or the record cannot be written (in the last two a worktree this attempt made is removed again, while clean). The spawn `cwd` gate's own rules apply unchanged. |
| Retry | `POST /api/spawn/{id}/retry` of a failed isolated run asks for `isolate` again, from the cwd the original run was admitted with (`RunWorktree.source_cwd`), never from the failed run's worktree, so the replacement gets a worktree of its own and a linked worktree source keeps its own HEAD. A recovery attempt of the same run also makes its worktree from that cwd. |
| Record | Just before the add, a run with no record gets one that says not made (`path`, an empty `base`), never over a completed one; right after the worktree is made, off the loop, the record is completed: a small owner-only `run-worktree.json` (`path`, `base`) in the run folder `subagents/<id>/` (`subagent_persistence_layout.write_run_worktree_record`), which the sandbox seals read-only (`subagents` is a `READONLY` leaf; `trust` is a read-write one, so the record is not kept there), and it is deleted with that folder. A not-made record is no worktree to every reader but the prune (`read_run_worktree_record` answers `None`; a recovery attempt never adopts its base). It is the one record of the worktree: `spawn_status` shows the live run's `worktree` and, once the run is off the registry, this record, redacted like the task text because with the sandbox off the run can write it (`run_views._worktree_field`). |
| Completion | When the run ends, off the loop (bounded, never raising), the event's NOTE line names the worktree's path and the commits `base..HEAD` (at most 20 short shas plus the count) or says it made none (`SubagentInfo.worktree_note`, carried by a single completion and by both the ok and the fail lines of the wave digest, whatever the outcome). A report that a Stop, a parent end or a reap publishes (`_force_reap`) does not wait for the run's own `finally`, so the report reads the line first when the record has none (`delivery.read_worktree_note`). |
| Removal | Only when the run's retention ends, at its stale-tombstone prune (`prune_stale_tombstones`, read from the run folder's record before that folder is deleted; the monitor sweeps it, after a restart too), which is the only remover: never when the worker finishes, and never at `spawn_release` or when the reaper expires an idle conversation, because a continuation goes to the recorded cwd until the prune removes the run folder it would resume from. The folder is re-derived from the run id and the repository git says the recorded path belongs to, and that repository must register a worktree at exactly that place. It is removed with `git worktree remove`, never `--force`, only while clean: HEAD still the recorded base, `git status --porcelain --untracked-files=all` empty (so a `status.showUntrackedFiles=no` config cannot hide a new file), no ignored files, and no tracked file flagged `assume-unchanged` or `skip-worktree` (which both `git status` and `git worktree remove` skip) still present in the folder. A record that still says not made is removed only when git locks that registration with its own add reason (`initializing`), then with `git worktree remove --force --force` (decision: [2026-12-15](../../decisions/2026-12-15-a-run-worktree-whose-git-worktree-add-never-finished-is-removed-with-force.md)); unlocked or locked for any other reason it is kept and logged. Any other worktree, a tree an older build left without a not-made record included, is never removed by the gateway and stays beside the repository. A refused or failed removal is logged and never blocks the prune. |
| Profiles | `crewmate_worktree.source_path` maps a registered `<parent>/<repo>-wt-<16 lowercase hex>` worktree beside its repository back to the same path in the repository, so an `aws.project_profiles` binding on the repository still applies. It runs git only for a path with a `-wt-` component (`RUN_WORKTREE_INFIX`, shared with the maker) or a `worktrees` folder. A dashboard follow-up worktree (`<repo>-wt-<branch slug>`) resolves as itself; one whose branch's last segment is exactly 16 lowercase hex characters still matches the shape, an accepted residual. |

### MCP Tool: `spawn_sub_agents`

Exposed via `kirocrew-core` MCP server. Unlike fire-and-forget `spawn_run`,
`spawn_sub_agents` is **blocking**: it spawns one or more sub-agents in
parallel, waits until all of them finish, then returns their collected
results inline to the calling tool invocation.

Blocking for the CALLER only. Submission posts one member per bounded deferred
step; waiting for the children, holding for the parent's slot grant and
collecting results are also `mcp_shared.DeferredTool` phases
(`spawn._SubAgentsStep`) the stdio dispatch loop steps, so a
parent parked on its children holds no worker and other sessions' calls on the
pooled backend are unaffected. A phase that finishes hands over to the next in
the same step (the pass that sees the last child end goes on to the slot probe,
and a granted probe to the collection), so the reply is not held for a loop tick
between them. Why that shape, and the in-flight report that
keeps the gateway's wedge detector from recycling a backend full of parked
parents: [`docs/architecture/mcp.md`](../../architecture/mcp.md#a-tool-that-only-waits-returns-a-deferredtool).
If the server exits for a pruned install while the parent is still parked, the
call is answered with the ids of the children it already spawned, marked still
running and not to be spawned again, rather than told to retry; their
completion events still arrive, while a mid-submission abandonment also names
the count of members not submitted or spawned, which may be resubmitted.
Collection steps only build result text. `on_settled` writes the tool's own SEL
row once the driver accepts that text; cancellation discards a collect result,
and the audited wrapper writes the tool's terminal invocation row once.

A member's result over `COMPLETION_KEEP_DEFAULT_CHARS` comes back as the
`spawn_run` summary plus a disk path, and that path is the `result_path` a
finished run's `GET /api/spawn/{id}` carries, never one the tool builds. The
gateway spells it with `agent_dir_for_display`; the MCP process runs on the
resolved data home, so a path built there would name a symlinked
`KIROCREW_HOME` by its target, not as it was configured. A status read that
names no `result_path` gets the whole result inline.

**A returned result is delivered once, and a reply that never landed loses nothing.** A
member the call returns inline still has its completion event, the other way its
result reaches the parent, and every completion route skips an announce only
when the parent's own call already returned every member it carries:

- **The mark follows the written frame.** The stdio dispatcher answers the call,
  then runs `DeferredTool.on_answered(written)`: True only when `respond()`
  reports the whole frame written to the client's own pipe, the descriptor the
  loop captured before any tool ran. A torn write, no id and a write that raises
  are not; nor is a frame that pipe refused or one written with no pipe
  captured, which `respond()` writes to `sys.stdout`, possibly the stdout
  suppressor's devnull. It is never True for a pooled backend
  (`install_liveness.is_pooled_backend`), whose frame lands in the MCP broker
  and whose relay to the client confirms nothing: there a whole write runs
  `DeferredTool.on_relayed(text)` instead, whose default is `on_answered(False)`
  (next bullet).
  `spawn_sub_agents` POSTs `mark-collected` from `on_answered` on True, for the
  members whose whole block the reply carries (`_carried_in_reply`; a member
  whose block ends past the cut, `MAX_RESPONSE_LEN` or what the calling engine takes
  (`mcp_reply_limit`), is left out, and with such an engine every member is when
  the call's closing records alone pass its limit). A cancelled,
  refused, abandoned, crashed or torn answer marks nothing.
  `spawn_status` sends the same mark for its one run when the read is a full
  read of a finished run (`done: true`, `outcome: "completed"`, no
  `offset`/`limit`/`grep`, no `result_meta`) and the whole reply after
  `sanitize_string` fits within that same cut, because that reply holds
  the result the completion event carries: it answers through
  `subagent_read_collected.StatusReadAnswer`, whose `on_answered(True)` POSTs
  it. A running, paged, grepped, over-cap or failed read, a stopped or failed
  run, a missing or unknown outcome, and a caller with no resolvable session
  answer plain text and mark nothing. The live done response includes
  `outcome` and `stopped`, matching the disk fallback, and `answer_finished`:
  True when the run finished its whole answer (`_answer_finished`, a `result`,
  not `partial`), the completion event's own test, so a stop that landed then
  is read as one. Each done row of `GET /api/spawn` carries it too; a record
  read back from disk does not. The
  gateway applies every rule below to that mark too, so a read in a later turn
  than the one that spawned the run flags nothing and its completion is still
  delivered.
- **A brokered reply is confirmed by kiro-cli's report of that reply.** On a
  pooled backend, `spawn_sub_agents.on_relayed` POSTs `mark-collected` once (one
  5 s timeout per network attempt, a refused connection retried after a short
  backoff; it runs on the
  dispatch thread that answers every session of that backend), with the members
  as `relayed_ids` (never `ids`, so a gateway that honours any `ids` mark answers
  it `400 ids_required`) and the SHA-256 `digest` of the text the frame carried.
  Each result record of the reply names its child by run id (`id`, on the direct
  path too), so the digest names that call alone: two calls whose children return
  the same text send different replies. The gateway refuses a relayed mark whose
  `digest` is not 64 lowercase hex characters (`400 invalid_relayed_mark`). It holds one only for a
  parent whose provider's capabilities say `reports_spawn_call_receipts`
  (`ACP_BACKENDS_SPAWN_CALL_RECEIPTS`: kiro-cli), under the spawning attempt like
  a written one, keeping on the record (`_inline_relay`) the parent's ACP
  session (`provider.session_id`) and the digest; for any other parent it flags nothing, so those completions are
  delivered as before. A written mark already held for the child in that attempt
  stays as it is. On a frame that names a kiro-cli session itself (never a
  native child's or a sessionless one), the shared ACP parser
  (`parse_session_update`) reports each `completed` `tool_call_update` of a call
  whose `tool_call` frame's trusted `_meta` pair names `kirocrew-core`'s
  `spawn_sub_agents` (bare or server-qualified) to `spawn_call_receipts`: the
  session's scope and the digest of its raw MCP result text
  (`rawOutput.items[].Json`, before redaction and the display cut). Any other
  ending reports nothing, and a second report of the same call (`toolCallId`)
  that differs voids it. Reports are process-wide, at most 1,024, the oldest
  dropped first; each drop is counted, and the first release that then misses a
  report logs the count once. The call is not matched by its ACP `toolCallId`: kiro-cli (3.8.1)
  sends the MCP request's `_meta.progressToken` as a request-scoped token
  unrelated to that id (`1` in the observed call).
  When the attempt ends, its release (`_settle_inline`) takes the report of each
  reply its relayed marks name: a landed attempt confirms a relayed mark only
  when its session reported that digest, and otherwise revokes it, as a turn
  that did not land would. So a reply the broker changed (a spill cuts a
  long one to a prefix and a file path), a stub's error frame for a request a
  lost relay left open (`_emit_error_frames`; the model may then go on and the
  turn land), and a reply reported in another session confirm nothing, and their completions are delivered. A parked cron
  completion is counted for the cron cleanup unless every child it carries was
  confirmed there. With the runtime fabric off, `spawn_status` sends no relayed mark.
  With the runtime fabric on, `kirocrew-core` is a shared stub for every chat, so
  every such reply is a relayed one, and the chat would be woken once per child its
  own call returned. The gateway then also holds a relayed mark for a parent on a
  harness in `spawn_receipts_fabric.REPORTING_BACKENDS` (every selectable harness
  but Antigravity, whose terminal frame carries no result), and the session handle
  notes each `completed` result of the parent's own session that names its run
  (`note_result`). It matches the digest alone, not the tool's name, which half of
  these harnesses leave off the frame: the reply holds each child's random run id,
  so only a session that received the whole reply can report it. A `spawn_status`
  read that would settle its run on a direct server sends the relayed mark too
  (`subagent_read_collected_fabric`); its reply ends with `[sub-agent run <id>]`,
  so its digest names one run. The harnesses above confirm that read the same way,
  and so would kiro-cli (no stored choice selects it: `"kiro"` reads as KAS): the
  shared parser notes only its `spawn_sub_agents` calls, so `note_result` notes its
  `completed` results that end with that tag. Antigravity
  confirms neither reply, so its chat is woken once more for each child it already
  read. KAS cuts each string of a tool result on the ACP wire from 30,000 UTF-16 units
  on, to its first 500, `...[truncated N chars]...` and its last 500 (an MCP result's own
  text is `rawOutput.response`; `message` and `content` then hold the notice the model
  gets), so with the fabric
  on `reply_digest` hashes a reply that long in that form on both ends
  (`spawn_reply_cut_fabric.cut_as_kas`), whether the harness reports it cut or whole. The
  form still names one call: the head holds the first child's run id, the tail a status
  read's run tag. Whether a harness other than KAS cuts a long result is not known; one
  that does confirms nothing for it. A reply the broker spilled (`response_spill_threshold_bytes`,
  256 KiB a line) confirms nothing either. An unreported reply still delivers every
  completion.
- **Only the caller's own children are marked.** `mark-collected` sets
  `SubagentInfo._collected_inline` on each named record whose
  `parent_session_key` is the authorised claim; an unknown id, another parent's
  child and a parentless claim mark nothing. Only a mark carrying
  `written: true`, or a valid relayed mark, changes anything: a `kirocrew-core`
  that marks with neither (one from before the mark moved behind the write)
  flags no record and touches no tab slot, so its members keep their completion
  events, a queued one included. A mark touches no tab slot itself: a tab that shows the parent
  takes the flagged ids only at the landed release of the turn that received
  them, where they go on `_subagents_inline_collected`, the synthesis turn's
  bookkeeping, and a completion of theirs already queued there is settled
  (`_settle_collected_on_slot`). The tab showing the parent is resolved by
  `_displaying_slot`, so a Task Runner result chat and a workflow result tab are
  settled there too.
- **A mark is pending until its turn releases, for every parent.** `written`
  means the reply's bytes reached kiro-cli's pipe, not that the parent's model
  finished with them: a cron deadline, a stop, a reap or a failure can still
  end the turn first. So for every parent, a dashboard tab's own turn included
  (a user who presses Stop after the reply reached kiro-cli still gets the
  result), whether or not a tab shows it, `mark-collected` holds the mark,
  pending (`_inline_state`, `_inline_token`), under an attempt of the parent's
  permit: the token `(key, task, epoch)`, the canonical key, the task holding the
  permit and the attempt's epoch (`SessionManager.turn_token`,
  `kiro_crew.parent_turns`). An
  attempt opens at the parent tool's spawn (`POST /api/spawn`), its done read
  (`GET /api/spawn/{id}`) or a landing note, and ends at `settle_turn` or
  `release`. A mark is held only under the attempt that spawned the child, and
  only while that attempt is open. The spawn names that attempt only when the
  parent's own session posts it (internal auth, `X-Session-Key`), and only the
  attempt that held the session's permit with its prompt in flight
  (`SessionManager.turn_prompt_in_flight`) when the request arrived, read before
  the handler awaits anything. It records it on the child
  (`SubagentInfo._spawned_under`) only if that attempt still holds the permit
  when the spawn returns. One `spawn_sub_agents` call is one spawning attempt:
  `wave.py` sends one `call_id` per call (12 hex characters) as a
  `POST /api/spawn` transport field, as it sends `batch_id`, and a later member
  records the attempt only when it is the one the call's first member named
  (`ParentTurnLedger.call_attempt`, which keeps the newest 1,024 calls). A
  `call_id` that is not ASCII letters and digits, at most 32 characters, is a
  `400` coded `invalid_call_id`; a body with none (an older client, the CLI,
  `spawn_run`) is judged by its own holding. A member the admission gate queued
  carries its attempt to the record the pump builds when it starts
  (`SubagentManager.carry_spawn_attempt`). A done read under any other attempt,
  or after the spawning attempt ended, holds nothing: the next turn, a sibling's
  injection or a compaction holding the permit flags nothing, and the completion
  takes normal delivery, a duplicate turn at worst and never a loss outside the
  two windows the Residual below names. Each engine notes landing where it
  already decides it
  (`note_turn_landed`: cron single and sequence steps, `TurnBracket.landed` for
  the `ChannelTurns` engines, Slack, the Slack transport loop, Telegram, the task
  runner, the heartbeat, `_inject_with_retry` for a completion's own turn, from
  its stop reason, and the dashboard runner for a turn that ended on `end_turn`,
  on any tab: `_turn_context_usage`). Each turn the runner re-queues (an empty
  response, a promise-only answer, a compaction, a leaked tool call, an infra
  retry) takes its own claim, so its landing never confirms the first turn's
  marks. `_inject_with_retry`'s in-claim retry settles the failed
  attempt first (`SessionManager.settle_turn`), and so does its re-load after
  the backend lost the session, so the retry's landing confirms only what the
  retry received. The cron CONTINUE re-prompt after a post-token error does the
  same (`cron_dispatch.py`, through the `on_resume` both cron engines pass), so
  the re-prompt's landing confirms only what the re-prompt received.
  `SessionManager.release` settles the holding it
  ends before it does anything else, including on the orphaned release of a
  session a reaper or reset popped: noted, the marks are confirmed, a relayed
  one only with kiro-cli's report of its call (previous bullet); not noted,
  they are revoked.
- **No route waits inside `_on_done`.** The cron and channel routes ask
  `_inline_verdict(mgr, sessions, carried)` before claiming the parent's
  session and again after the claim, and the tab route asks it at entry and
  again after waiting out the tab's turn. *Confirmed* (every member it carries,
  `_WaveDigest.carried`, was returned in a turn that landed): acknowledged, with
  no claim and no turn. *Pending* (every member's mark is still held under one
  live holding): the completion is parked (`_park_inline`) and the route returns
  at once, so `_ON_DONE_TIMEOUT` never resets a live parent on its behalf. Its
  owed delivery marks are taken off the record and `_delivery_queued` stops the
  run loop's `delivered` tombstone, as for a queued tab completion; a restart
  before the settle therefore finds the folder untombstoned, `list_orphans()`
  re-announces it, and the result pruner never deletes it. *Deliver*: anything
  else, a revoked mark included. At the release, `_settle_inline` runs the
  parked completion through its route again on a task and writes the owed
  tombstones once that route delivered (`settle_queued_delivery`). A parked
  completion whose parent was retired meanwhile takes no route (`_finish_parked`,
  through `suppress_retired_delivery`). A parked tab
  completion is routed from the tab the parent shows then, by the steps
  `_subagent_done` takes for a fresh one (`_parent_tab`, `_route_completion`),
  so a tab that closed meanwhile, or whose window cannot be read, hands it to the
  parent's own route. Its held
  wave siblings go back on the record first, so a tab turn or queued card that
  takes it owes them to its consumption (`_defer_queued_delivery`). A re-routed
  completion of a cron parent is counted in `_cron_injecting` before the cron
  `finally` decides its reset, on the cron route and the tab route alike (the
  tab's turn runs on the cron session); the tab route holds the count until the
  tab's turn has delivered it, then runs the deferred reset
  (`_reset_cron_parent_when_idle`).
- **The cron route starts no session for a gone parent.** A `cron:` key is
  stateless, so a session started for a completion would hold none of the run
  and take the result as a new, unattended task. The route asks `has_session`
  before its claim, so a gone parent starts no session; the claim waits out the
  cron turn, and a parent that ended meanwhile comes back `is_new`, which the
  route resets before its release. Either way nothing is injected, the bell
  carries the result (a silent run rings none), and the report is recorded
  undelivered (`_report_undelivered`), so the next start announces it again.
  For the same reason `_inject_with_retry` gives a cron parent up when its
  backend lost the session, instead of re-loading it. A reap therefore leaves a
  parked completion of the run to the bell. What is told apart is a session
  that is gone or new, not whose it is: a live session on the key is continued,
  so a later run of a persistent job (same `cron:<job>` key) takes an earlier
  run's completion, and so does the session a hard Stop's respawn
  (`_respawn_as`) started.
- **The cron route's cleanup never resets under a live turn.** The route's "last
  subagent done" cleanup (`_reset_cron_parent_when_idle`) runs
  `reset(parent_key, skip_if_busy=True, skip_if_injecting=True)`, which declines
  while a turn holds the session or while `_cron_injecting` counts the key.
  Both are read under the reset's own lock, atomically with the pop. Who holds
  it decides the rest. Every branch that retires a key goes
  through `CronService.retire_finished_session_key`, which leaves a key the job's
  live run registered (a newer run, waiting for the permit or holding it) to that
  run's own finalizer, unless that run is done with it. Each cron engine marks
  the key it registered as it releases the session (`CronService.finish_session_key`,
  in the single run's and each sequence step's `finally`), and a marked key is
  retired here even while the run's claim is live: a sequence on a later step,
  or a run between its `finally` and its claim release. Registering the key
  again, by any run, takes the mark off:
  - the reset happened, or no session was left: the job's active-session key is
    retired;
  - the reset declined while `_cron_injecting` still counts the key (another
    delivery began after this cleanup's own read): the session and the key are
    left to that delivery, whose own cleanup runs this reset again after it
    delivers;
  - a cron run's own task holds the permit (`SessionManager.turn_holder` is in
    `_cron_runs_holding`, which `_cron_callback` fills from before the run's
    first acquire to its end): the session and the key are left to that run's
    finalizer (`cron_turn.py`, or `cron_turn_sequence.py` for a step), which
    resets the session once nothing is pending and retires the key;
  - any other turn holds it, on a tab that shows the job or a person's own: that
    turn keeps the session, left to the idle sweep, and the key is retired;
  - a reset that raises leaves the key registered, so the reaper can still
    target the session.

  The channel route resets only an injection attempt that timed out, after it
  claimed the session itself.
- **Residual:** each of these plays one duplicate turn and never loses a
  result: a mark processed after its spawning attempt ended; a member spawned
  while no prompt of its turn was in flight; a queued member whose carried
  attempt a gateway restart dropped, or that ends before it starts (its
  synthetic terminal record names no attempt); a member with no `call_id`
  whose own holding changed between members; and a returned result received by
  a turn on an engine that does not note landing: a monitor nudge into a Slack
  thread, a webhook `hook:` session, a channel agent (whose lifetime lease also
  parks such a completion until the agent ends), side threads, workflow agents,
  Issue Radar and the Auto-Improvement app's runner. Two windows can still lose a
  result, and both need kiro-cli to stop waiting for a call the server is not
  told to drop: a cut turn's `spawn_sub_agents` call whose first member's POST
  reaches the gateway only after the successor's prompt is in flight (the MCP
  server held the call's first step past the successor's whole start), when
  the backend keeps that call running after `session/cancel`; and a call
  kiro-cli gives up on without sending `notifications/cancelled` (the stdio
  dispatcher drops a call it is told about), whose answer is still written into
  the open pipe while the same turn goes on to end on `end_turn`, so that
  turn's landing confirms a result it never read. How kiro-cli ends an
  abandoned call is not documented upstream and no test pins it; #25261
  tracks getting it confirmed. Members are judged against Kiro Crew's own
  `MAX_RESPONSE_LEN` cut; a harness with a smaller cap of its own (Claude Code
  saves an oversized MCP result to a file) can drop a member a whole frame
  carried.

Each sub-agent runs as its own Kiro Crew-owned ACP session (via
`SubagentManager`), so its text and tool calls stream live to the Activity
tab (`subagent_spawn` / `subagent_chunk` / `subagent_tool` /
`subagent_tool_result` / `subagent_done` WS events) while the parent blocks. Its thinking streams too, as
`subagent_thinking` `{id, slot, text}`: the `EVENT_THINKING_CHUNK`s go through one
`StreamRedactor` per run, so a credential split across chunks is caught: a held
run that is one plain word closing a sentence (`ends_plain_sentence`), with no unit
the rule table still reads in it, goes out with its chunk (`release_sentence_end`,
as in the chat's reply stream); a frame between two thoughts, from any sender, releases only what
cannot begin a credential and keeps the redactor's context (a co-tenant's
`runtime_global` frame releases nothing), and the run's end lands the rest. The
text is kept in `SubagentInfo.streaming_thinking`, bounded by `cap_streaming_text`,
and never joined to the result, its file or the parent's report. It goes only to sub-agent
subscribers, and the card draws it collapsed above Output, client-side only (no
snapshot replays it). No channel gateway receives sub-agent frames, so none sees it.
The run's text goes through a second `StreamRedactor` per run as its thinking does
(a plain sentence end goes out with its chunk, any other frame but a co-tenant's and
each prompt's end release only what cannot begin a credential, and a Stop-hook
continuation and the run's end land the rest), and each piece it sends is read alone
too, as every chunk was, so a link or credential cut across two `subagent_chunk`
texts reaches the card hidden as whole-text redaction hides it, within the stream's hold
(a link longer than it can still arrive in pieces). `SubagentInfo.streaming_text`,
which the reconnect snapshot and a stopped run's partial read, carries what that
stream sent, so a run stopped mid-word leaves out only the text the stream still held.

Native kiro-cli `subagent`/`use_subagent` crews run inside the parent's
kiro-cli process rather than as Kiro Crew-owned sessions. Kiro Crew surfaces
those in the Activity tab too, by observing kiro-cli's sub-agent
notifications — one card per sub-agent, with each inner tool call and its
output attributed to the right card. Claude Code's Agent tool on the claude
backend gets the same cards from the adapter's `subagent_update` notifications
([claude-code-provider](claude-code-provider.md), "Native subagents"), and so does
each agent of a Claude Code Workflow run, from Claude Code's raw SDK messages
(claude-code-provider, "Claude Code's background tasks, Workflow agents and retries").

A Workflow agent's row (`raw_sdk_workflow_cards.BackgroundCardRow`) carries four
fields beyond kiro-cli's shape, which `_native_subagent_sync` reads off that row type
only, so a wire row naming them changes nothing: `label` and `model` (on the card's
`subagent_spawn` / `subagent_done` frames and reconnect snapshot, redacted, 200
characters), `result` (the card's result when no output reached it, redacted, 2,000
characters) and `background`. A resume of its card id is refused with
`native_child_not_resumable`, and running ones are counted at the parent
(`report_native_children`). A `background` card outlives the turn that drew it: the
turn's end keeps it open while the slot's client still runs it
(`_keep_background_open`, `live_background_card_ids`), unless Crew cut the turn short
with a Stop or a recovery; it closes as interrupted when the client loses the run, its
session replaced or its process ended (`on_background_cards_lost`), or no longer runs
it at a turn's end. The next turn's tracker carries it, a closed one too so a later
roster draws no second card (`_carried_background_native`); the staleness sweep never closes
it, and it never counts as an open native crew for the auto-approve rung or as a
child the turn waits on (`_last_turn_children_announced`). A turn released with no
terminal event follows the same rule (`_keep_background_open_at_release`): an error
keeps open what the client still runs, while a cancel or a reset or discarded
session closes it; a landed turn's release closes it only when the session goes or
Crew cut the turn short. Only the dashboard chat turn that marked its stream draws
the rows (`_expect_background_draw`).

```python
spawn_sub_agents(agents=[
    {"prompt": "list python modules"},
    {"prompt": "summarize last 5 commits"},
])
```

Parameters:
- `agents` (list[dict], required): at most `SPAWN_BATCH_MEMBERS_MAX` (128) members, the one bound `spawn_run.tasks`/`agents` share, checked before any deferred state is built because the parked step retains the list until submission finishes; each deferred step posts one member; each item is `{prompt: str, agent_or_mode?: str}`; `prompt` is held to `MAX_LONG_STRING`, the brief bound above, which its schema serves as `maxLength` and names in its description; a longer prompt is never cut: that member alone is refused with the validator's `agents[<i>].prompt: exceeds max length` error, listed in the reply's `spawn_errors` while the other members spawn, and a call with no member left to spawn returns that error; `agent_or_mode` is clamped to `MAX_SHORT_STRING`, and the handler copies only those two fields into the parked step (a batch retains its members until each is submitted, and drops them once the last is posted), so any other key a caller sends is dropped, not retained and not refused. Entries with an empty prompt are skipped. Each retained spawn-refusal line is bounded to `_SA_ERROR_MAX_CHARS` (800).
- `shared_brief` (str, optional): the same as on [`spawn_run`](#mcp-tool-spawn_run). A member whose prompt and shared brief together pass the bound is refused alone, like one whose prompt does.
- `cwd` (str, optional): absolute path to launch all sub-agents in. Must be under a configured `subagent_cwd_allowed_roots` entry (default: `~/workspace`, `~/workspaces`, `~/workplace`, `~/workplaces`), same validation as `spawn_run`.
- `include_memory` / `include_lessons` / `include_project` (bool, optional, default `true`): the same batch-wide context switches as `spawn_run`.
- `silent` (bool, optional): the same batch-wide completion-notification switch as `spawn_run`.

Blocking wait semantics:
- Each sub-agent is spawned via `POST /api/spawn` (with `parent_session`), then the handler waits until every sub-agent reports `done` (or `error`). **The wait is woken by the child's own ending.** One pass reads the unsettled members in order with `GET /api/spawn/{id}?wait_secs=N`, which the gateway holds until that run's record flips `done` (see [`GET /api/spawn/{id}`](#dashboard-api-post-apispawn)), so the pass returns the moment the last child ends. One budget of `POLL_INTERVAL` (2s) covers a whole pass: a step never keeps its pool thread longer, and the next pass is due when the budget is spent.
- **The 2s interval is the fallback, not the path.** A pass that could not wait on the gateway is repeated `POLL_INTERVAL` after it started: the member has no live run to wait on (queued behind the cap, or its read failed), the gateway answered without holding (a wake-up lost to a gateway restart, a record replaced under the read), or no held read was free. Held reads are bounded process-wide (`_HELD_READS`, half of `DEFERRED_STEP_WORKERS`): a held read keeps a step-pool thread, and one pool serves every parked call of the process, on a pooled backend every session's. A wave that finds none free reads without `wait_secs` for that pass. A held read's client timeout is the plain read's 10s plus the hold, so the hold never eats the answer's margin.
- An errored/crashed sub-agent is treated as settled so one bad agent cannot keep the loop spinning until the deadline.
- A member that is accepted but not started answers `queued: true` with `done: false`, and when the gate DEFERRED it (its own `reason_detail` sentence, sent only while the deferral is in force; the parent-wide `reason` label is last-writer-wins and not trusted for this) it SETTLES the wait: the call returns once every member is done, errored or deferral-held, so one gate-deferred member does not hold a dashboard parent's turn inside the tool for up to `max_wait`. A member queued only behind the concurrency cap (`concurrency_limit`) or waiting to resume is NOT settled: it drains with the wave, and the tool returns its result (a sub-agent parent still waits for its own slot grant afterwards, `_ResumeHold`, which follows its children). Done and queued members are not polled again; an error settles only the pass it was seen in, since it can be one failed poll of a running member. A queued member is reported ONCE, in the `{"status": "queued", "agents": {id: reason}}` record (the reason is its current wait, `queued_wait_text`), never as an `error` member too: a caller shown an error for accepted work dispatches it again. Its result arrives later as a completion event, and it is never marked collected. A queued member that already ran and waits to resume (`resuming: true`) is reported under `still_running` as `waiting_to_resume`, never as not started. "Held" is read off `queued: true` only, never off a 404's prose. The gateway sends `error` only on a finished row, so a final poll that answers `error` without `done: true` is a read that failed (a timeout, a 404, a 503): it says nothing about the child, which may still be running, so that member is reported under `still_running` as `unread`, never as an `error` entry, and is not marked collected.
- The call pings `POST /api/session-keepalive` every 30s, in every phase (submit, poll, the parent's slot hold), so the gateway's `is_responsive()` does not flag the (legitimately long-blocked) session as stale and SIGTERM the ACP subprocess mid-poll. The `wait` tool pings the same endpoint for the same reason but on a **5s** interval and with a body, because there the reply doubles as an early-end control channel (see `modules/learn-cron-dashboard.md` § Wait countdown and early end); this loop ignores the reply. Its body is the call's heartbeat: `tool_call_id` and `phase` (`mcp_caller.heartbeat_fields`) and, while polling, `subagent_ids`, the members it still waits on, so the parent's `spawn_sub_agents` call, a sub-agent call under the per-call silence timer (`acp-client.md`, "Per-call silence timer", 10 min by default), is judged by its children's own latest activity, and a child mid-tool, waiting on a person or not started yet counts as moving. While the batch is submitted or the parent waits for its slot it names no member, and the beat itself is the call's activity. `spawn_run` beats the same way, every 30s, while it submits its batch.
- `max_wait` defaults to 7200s (2 hours), clamped to `[60, 7200]`, and is configurable via the `KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT` environment variable. The deadline uses `time.monotonic()` and starts when the last submission step finishes.
- Returns a newline-separated list of per-agent JSON results (`status`: `completed`; `stopped`, with a `note` in the completion event's words, for a run that was stopped: not a finished result, or a whole answer when the stop landed as it finished; or `error` for a run that finished badly), followed when they apply by the `still_running` envelope, the `queued` record of members not yet started, a `resume_pending` note, an `unknown_acceptance` record of the members whose `POST /api/spawn` failed in transport (`transport_error`: the gateway may have accepted them, so they are never listed as `spawn_errors`; with no confirmed member the call says `acceptance status is unknown`, as `spawn_run` does) and a `spawn_errors` record, all redacted for credentials, inside URLs too. A failed child's result entry
carries its retained transcript in a `text` field, summarized past
`COMPLETION_KEEP_DEFAULT_CHARS` to the same disk-path pointer a completed child's
result uses. When the reply would pass `MAX_RESPONSE_LEN`, the cut falls in the
member results (`…[response truncated]`) and the closing records follow it whole
(`_SubAgentsStep._fit_reply`), within the same cap: a member past the cut is not marked
collected, and the records reach the caller nowhere else.
- **The result is held until the parent holds its slot again.** A `subagent:<id>` parent yielded its lane slot for this wait (W3); once every child is settled the tool long-polls `GET /api/spawn/{parent}/resume?wait_secs=8` (`_ResumeHold.probe`, one probe per deferred step) until `granted` — each request is held server-side on the grant event, so there is no grant interval — bounded by the same `max_wait` deadline. `known=False` (finished run, other incarnation, legacy gateway error payload) and a chat-turn parent release the hold at once. If the deadline passes while the slot is still ungranted, the children's results are still returned, followed by `{"status": "resume_pending", "parent": id, "note": ...}`.
- **The wait expiring is a fact about the call, not about the children.** When the wait ends with sub-agents unsettled (`max_wait` passed, or a member's last read failed and it is `unread`), the result ends with ONE envelope `{"status": "still_running", "task_ids": [...], "states": {id: "running" | "waiting_permission" | "waiting_to_resume" | "unread"}, "waited_secs": N, "query": "spawn_status/spawn_list", "note": ...}`, where `waited_secs` is how long this call waited, at most `max_wait`. Members accepted but not started are not in it: they are reported in the separate `{"status": "queued", "agents": {id: reason}}` record described above. Those children are NOT cancelled, NOT marked failed or timed out, NOT marked collected (so their completion events still inject), and keep their own execution budget (`subagent_timeout_secs`); the tool's own SEL outcome is `partial` with a `still_running` count (the audited wrapper writes its generic `completed` row for the invocation as well), while the reply reports which children remain unfinished. Settled siblings' results are still returned inline in the same reply. A `subagent:` parent gets no completion event (its children's completions ring the bell only), so for it the `still_running` and `queued` notes and the abandon reply say instead that those messages will not reach it and to read a listed run with `spawn_status`; a reply cut for it ends with a `{"status": "past_the_cut", "task_ids": [...]}` record naming the members whose results did not fit, which are not marked collected.

Difference from `spawn_run`: `spawn_run` returns immediately and delivers
results later via completion-event injection; `spawn_sub_agents` blocks and
returns the aggregated results directly, so the calling agent can reason over
them in the same turn.

## Orphan Recovery & Tombstoning

Folder-per-agent persistence at `~/.kiro/crew/subagents/{id}/`:

```
~/.kiro/crew/subagents/{id}/
  state.json      # {id, task, label (when the caller gave one), agent, parent_session, started, pid, turns, last_tool, ...}
  result.txt      # result text (APPENDED per streamed chunk, started afresh at each attempt's first chunk; rewritten whole from memory by a claimed completed ending, capped in place by any other)
  tombstone.json  # {id, task, parent_session, started, died, cause, outcome, result_available, ...} (written on failure/orphan and on delivery)
```

`subagent_persistence.py` is the import path for this layer. It keeps two of the readers
that sweep every run folder -- the panel records (`read_panel_records`) and
`prune_stale_tombstones` with its session-file cleanup -- and is a
`kiro_crew._facade_mirror` facade over four owners: `subagent_persistence_layout.py`
(run-folder paths, the registry root, the cleanup identities, the owner-only record
write), `subagent_persistence_dismissals.py` (panel dismissals and the record-key
ceilings), `subagent_persistence_state.py` (creating the folder, its execution context,
`state.json` reads and locked writes, the tombstone reads, retention promotion, result
streaming, a session's memory mode) and `subagent_persistence_tombstones.py` (the
finished result, the tombstone, owed and retried, delivery, the slow-command log,
deletion, orphans and leaked processes). New work goes to the owner of its
responsibility; a patch of `subagent_persistence.<name>` reaches every owner holding the
name.

`state.json` carries no run status. No ending writes one back (a completed
ending rewrites the file only to record `result_complete`), so a status written
at creation would read as running for every finished run. A run that recorded
`result_complete` and has no tombstone yet is `completed`. For any other run, the ending is
the tombstone's `outcome`, then its `cause` (`classify_persisted_ending`), and a
folder with no tombstone has recorded no ending yet. With the `runtime_fabric`
preview on, `GET /api/spawn/{id}` answers such a run as done and `completed` when
its `result_complete` is true: the answer on disk is whole, and the tombstone waits
only for its delivery to the parent.

### Gateway Restart Reconciliation

On startup, `SubagentManager` scans `~/.kiro/crew/subagents/` and reconciles:

1. **PID alive** → kill process group, deliver result if available, tombstone if not
2. **PID dead + result.txt exists** → deliver result to parent session
3. **PID dead + no result** → tombstone (`gateway_restart`) and the `lost to gateway restart` notice, unless the run recorded a whole answer without text (below)

Before that scan, `_end_leaked_processes` reads every tombstone flagged `leaked_process`
(`list_leaked_processes`): a run whose kill, in its own teardown or in a reap, left the
process standing. Its outcome already reached the parent, so it sends no notice; it ends the
pid `state.json` records through the same guarded kill as step 1 (`_end_orphan_process`,
audited `orphan_reconcile_kill`), and `clear_leaked_process` drops the flag, keeping the rest
of the tombstone, unless the kill `failed`, in which case the next start tries again. A live
pid the identity check cannot vouch for (`subagent_manager/pid_record.py` `is_recorded_process`
False) is not signalled. On Linux the PID record carries `pid_incarnation`
(`platform_compat.process_incarnation_id`: start ticks plus boot UUID), and only a live pid with
that same identity is the run's, whatever the wall clock did since. When the identity could not be
read (a `/proc` that hides the boot UUID), at the record (`pid_incarnation` is then the start ticks
with an empty boot part, or null without them) or now, and
the start ticks do not rule the live pid out,
`_end_orphan_process` signals nothing and returns `unreadable`: the `leaked_process` flag stays, or
is set on an orphan's tombstone (which is then not resumed automatically), so the conversation
is held and the next start tries again. An orphan whose kill `failed` is flagged and held the
same way. The sweep adds every orphan's pid record to the manager's `_held_orphans` when it lists them and
drops each it judges free, so one it fails to judge stays held. `_leaked_process_holding` judges by that
record, so it holds before the tombstone is written and when `state.json` can no longer be read, and drops it once the pid is gone. `continue_conversation_async` waits
(`_orphans_judged`) until the sweep has judged every orphan's process, and past
`_ORPHANS_JUDGED_WAIT_SECS` answers `conversation_busy`. An exited process not yet
reaped counts as not running (`_is_pid_alive`). A record with no `pid_incarnation` field
(an earlier version wrote it) falls back to `_is_orphan_process`, which
compares the `/proc/<pid>/stat` start time with the wall-clock `pid_recorded_at` and is False
without `/proc` (macOS, Windows). `_end_orphan_process`
returns `unverified` for it, never the None that means not running, and the flag is dropped
with a WARNING naming the pid and saying the process may still be running, because the next
start would read the same answer. The restart kill therefore signals only where `/proc`
identity holds, which is Linux: on macOS and Windows a leaked process is never ended at
restart, and the log says it may still be running rather than that it is gone. A kill that
keeps failing keeps its flag, and so its folder, which `prune_stale_tombstones` skips while
flagged; that retention is intended -- one guarded retry per gateway start, bounded by
restarts -- because dropping the flag would leave a survivor the record no longer names. A
flagged folder whose `state.json` is missing or unreadable names no pid, so
`list_leaked_processes` returns it as `{"id": <folder>}` and the flag is dropped with a
WARNING; skipping it kept the flag, and the folder, forever. Each outcome logs its own
words: `killed` says ended, `refused` says the lease table left it to other tenants,
`failed` says the next start tries again, and a pid that is not running says already gone.
Once the parent acknowledges a leaked completion, the `delivered` tombstone write also
unlinks the parent's workspace copy (`agent-<id>.md`), as a clean delivery does. A later
tombstone write that carries no outcome (a delivery acknowledgement) keeps the flag, as it keeps
`outcome`. Off the event loop on Windows, `_read_tombstone_at` reads the prior file through
`read_bytes_with_retry`, so a sharing violation from a brief hold is retried within the
replace budget rather than taken for an unreadable record; a hold that outlasts it, or a
corrupt file, still drops the carried fields with the one WARNING. A completed run whose leaked completion was queued, digest-held or left as an
undelivered notice on a dashboard parent keeps its `completed` outcome, so the gateway's ledger
owes it a `delivered` mark: the owed `SubagentDelivery` carries `leaked_process` (read from
`SubagentInfo._leaked_process` where the debt is taken, in `_defer_queued_delivery`, the wave
digest's held members and the undelivered-notice ledger), and the drain's settle
(`settle_delivered_batch`, which `settle_queued_delivery` also goes through) writes the
`delivered` tombstone with `leaked_process: true` and `outcome: completed`, so the next start
ends the survivor as it does for a direct delivery. Not covered: a run that published its own
report before a reap's kill failed keeps the `delivered` tombstone that report writes, with the
failure on the audit row only.

The kill in step 1 is audited on its result, in the reaper's vocabulary: `_kill_orphan_pid`
returns `None` once the process is gone (signalled, or already exited by the time the signal
went out — nothing to kill is not a failure) and otherwise the failure it raised
(`PermissionError: …`). Before the signal the kill passes the runtime-ownership gate
(`authorize_runtime_kill`: a shared runtime carries other tenants, and the per-run
`state.json` is no authority over them) and the teardown barrier
([runtime ownership](runtime-ownership.md)). `orphan_reconcile_kill` is audited `refused`
(the gate or the barrier declined, and no signal was sent), `killed`, or `failed` with that
reason in the row's `error` — never `killed` for a process the kill left standing. The folder
is tombstoned either way, so the row is the only place the process's fate is recorded. The
signal is awaited through `platform_compat.kill_pid_async`: the reconciliation runs on the event
loop and the Windows kill is a `taskkill` spawn that waits up to five seconds for its target,
so that wait runs on the subprocess executor while the loop keeps serving (POSIX `os.kill` is
non-blocking and runs inline). The run's `result_path` (set in `_run_inner_impl` before the
stream loop) and the orphan notice's `Result saved at` line come from `agent_dir_for_display`,
which resolves the run directory (a realpath that opens every path part on Windows), so both
are built with `asyncio.to_thread` (`test_subagent_result_path_off_loop.py`).

A surviving `result.txt` is not by itself a result. It is appended per streamed
chunk, so it is non-empty from the agent's first token and a size check cannot
tell a finished answer from an opening sentence, and an append that failed leaves
a hole. So a run that claimed its completed ending (the ending claim above)
rewrites `result.txt` whole from the text it holds in memory — capped in bytes at
character boundaries (`cap_result_bytes`), written by temp file and rename,
fsynced with its folder; an empty answer leaves no `result.txt` at all — and only
then records `result_complete` in `state.json`, both in one drained worker
(`write_finished_result`). That text, and the completion event's result of every
ending that gets past the stream loop, first lose kiro-cli's complete `[STEERING
steer-…]` acks (`messaging.driver.strip_steering_markers`): the line acknowledges a
steer the host or the parent sent, and it is protocol, not the answer. Each line
that only quotes a directive tool's marker goes too (`session_directive.strip_quoted_markers`). The
text is finished, so an unclosed `[STEER…` tail is the answer's own and stays. The
turn-limit and escalation bails' completion result loses them too, with its `[OPTIONS:]`
tags (`limit_bail.keep_limit_partial`). A streamed file an ending caps in place keeps
them. The alternation placeholder the model repeats at the start of a prompt after
one that ended on a tool result never reaches the text, the streamed file or the
live partial: every prompt of the run streams through `alternation_echo.drop_echo`
([messaging](messaging.md)). A failed write records `result_complete=False` and
falls back to capping the streamed file in place. A flag write that a Windows
reader holding `state.json` refuses (`PermissionError`) is retried off the loop
for up to 5 s, since `update_state`'s rename retries
only by count; past that it returns False and logs a WARNING naming the run
folder, so the flag lands late or not at all. Every other ending -- the
tail's, the turn-limit and escalation bails, the deadline, a cancel, a raised
error, a reap -- caps the streamed file in place (`cap_result_file`) and records
`result_complete=False` in the same worker, once, from `_run`'s `finally` before
its report is spawned, so the 512 KB bound holds for partials too, and a whole
answer a stop got to first is never flagged. The run is `done` by then, so
`_conversation_busy` does not count it, and the cap holds its conversation
(`_abandoned_state_writers`) until the worker lands: a release mid-write would
write `keep` on the loop for the worker's whole-file `update_state` to roll back
(`test_the_final_cap_of_a_done_run_holds_its_conversation`). The hold is kept
per worker, so an earlier write of the run still detached past its drain
landing first does not release the cap's hold; the last worker to land does
(`test_the_hold_lasts_until_the_last_writer_of_a_run_lands`). Only a
cancel-recovery respawn skips it, since its next attempt starts the file
afresh. The cap rewrites the file in place rather than by rename: it only
shrinks, so a full disk cannot refuse it, and on Windows a reader holding the
file shares writes but not the delete a rename needs. An attempt's first text chunk starts the in-memory partial
(`streaming_text`) and `result.txt` afresh, so a respawn never glues its text to
the interrupted attempt's, and that partial stays where readers look until the
new attempt has text. The two restart on their own facts: the partial on the
attempt's first chunk whatever the disk does, the file on the first write that
succeeds, so a `result.txt` that cannot be written (a full disk, a removed
folder) never costs the partial a Stop delivers, which is then the only copy.
Until a write succeeds, each chunk starts the file with everything the attempt
has streamed so far, not with that chunk alone, so a refused first write leaves
no hole at the head of the fragment a restart finds. That write grows with the
answer, so it runs off the loop in a worker drained like a state write
(`_start_result_file`), and the live partial takes what the run's text stream
sends of the chunk before it, so a Stop landing in that wait still delivers that
text (not the run the stream still holds). Later chunks append in the
same kind of worker (`_append_result_chunk`), each awaited before the next, so
they land in order and the loop never resolves the run folder or opens the
file. An append the disk refuses sends the next chunk back to that start
write, so a lost chunk leaves no hole mid-file either. While the disk keeps
refusing, each chunk retries the start write in that worker; a refusing disk
fails at the open (a removed folder) or the first block (a full disk), so a
retry writes nothing and never runs on the loop.
That first write is a temp file and rename (`write_result_chunk(fresh=True)`),
so a write that fails leaves the earlier attempt's partial on disk rather than
an emptied file. The file is written as streamed (`newline=""`), LF on every
platform, as the whole rewrite is. `subagent_persistence.result_is_whole` reads the flag.
Reconciliation classifies a non-empty `result.txt` with it —
`result_available` with it, `partial_result` without — and the
`partial_result` notice tells the parent the text is an unfinished fragment
rather than pointing it at a result to read. A finished run's
`gateway_restart` tombstone records `outcome: completed` and its notice is `ok`
(✅), with or without text, so the panel, the notice and the task queue's boot
probe give one verdict; the notice is chosen from the same record
(`result_is_whole`), never from a caller's say-so. What remains: a restart
between the claim and the flag write reads a finished answer as a fragment, the
safe direction; the flag never vouches for bytes an OS crash lost. A stream that
ended with no complete event (the transport died between chunks) classifies as a
success live but is not whole, so it is completed live and announced as a
fragment after a restart.
`test_subagent_stop_reason_consistency.py` pins the order, the endings and the
write; `test_taskq_reconcile.py` pins the probe.

No result is not no work. A run the restart caught before its first token has no
`result.txt`, but its CONVERSATION — every turn and tool call kiro-cli persisted
under `~/.kiro/sessions/cli/{sid}.json` (+ `.jsonl`) — is a file reconciliation
deliberately keeps (retain-by-default), and `spawn_continue` re-seeds the session
map from the run's `state.json` to resume it after a restart. The `lost to gateway
restart` notice, and the `cut off mid-turn by gateway restart` notice of a run that
streamed a fragment first (which is what a long run usually has done), therefore
carry the run's progress (`turns`, `last_tool`) and the
resume handle (`spawn_continue(conversation="<owner>", task=...)`, where the owner is
the `conversation_key`'s subagent id when the run was itself minted by `spawn_continue`,
else the run's own id — one session-map key per sid; an owner holding a quote, backtick, backslash, space or control is not quoted, and the run's own id is, `_QUOTABLE_OWNER`; a backtick in `last_tool` is written as U+02CB so the command cannot close its code span) — `orphan_resume_hint` — but ONLY when the conversation is resumable by the one rule
`SessionMap.get` applies before it hands a sid out, `session_map.session_files_resumable`
(for kiro-cli the `.json` present and the `.jsonl` holding at least
`_RESUMABLE_JSONL_MIN_BYTES`; for any other backend `session/load` decides, so the
handle is offered and `spawn_continue` refuses typed if the session is gone). A pruned,
released or never-started kiro-cli conversation is therefore never advertised. Without
the hint the parent re-spawns from scratch and pays for the same tool calls twice.

**Orphan delivery is wired** (not a stub): the gateway registers `on_orphan_notify` (session injection — rides the parent slot's batched pending-failures drain) and `on_orphan_dm` (fallback). The DM fallback collects every undelivered orphan across the reconciliation scan and sends ONE digest message (`"N subagent(s)…"`) — never N pings; a lone orphan keeps the plain per-agent message. The sweep starts with the reaper, before the dashboard has restored the tabs those notices go to, so the gateway builds its manager with `hold_orphan_notices=True`: the sweep ends every orphan's process at once, then holds the notices until `release_orphan_notices()`. `run()` decides in a `finally` after the dashboard (or API-only server) start. A started dashboard releases them once `DashboardState.startup_tabs_rebuilt` is set, from a tracked background task so the boot never waits. `finish_slot_list_rebuild()` sets that event and nothing clears it, so a waiter that arrives later still sees it. Its two callers are `channel_slot_reconciler`, after its first complete pass, and `_restore_dashboard_sessions` when no reconciler started (channel surfacing off), where the event is already set when `run()` reads it and the release is immediate. A complete pass has published every tab it surfaced (`_sync_dashboard_slots`, before the pass returns), so a channel conversation's rebuilt tab is in the slot table and `has_dashboard_surface` finds it when the notices go out. The API-only server, whose state restores no tabs, and a failed start release at once, so the sweep can still send the owner DM digest. The hold is bounded by `_ORPHAN_NOTICE_HOLD_SECS` (300s), which also covers a reconciler whose passes never complete; a hold that runs out sends the notices by the same rules, the digest DM included, and a sweep cancelled while it holds writes no tombstone, so the next start announces those runs. A manager built without the hold sends them at once. Pinned by `test_subagent_boot_orphan_announcement.py` and `test_slack_gateway_run.py::TestOrphanNoticeRelease` (`test_a_channel_parents_notice_waits_for_its_rebuilt_tab` drives the real reconciler).

**A notice queued for the parent agent owes its tombstone to the drain.** `slot._pending_subagent_failures` lives only in memory, so a run whose notice waits there keeps no tombstone that would exclude it from the next start's reconciliation. `on_orphan_notify` receives the record the notice owes as a `SubagentDelivery` (`tombstone`: the boot fields, outcome included; `orphan_carried_fields` bounds them where they are built, `last_tool` to 80 characters and `pid` and `turns` to integers, because the ledger's entry cap bounds how many records it holds and not how large each is), notes it on the slot's delivery ledger under the queued text and returns `ORPHAN_NOTICE_OWED`; the reconciliation scan then neither sends the owner DM nor writes a tombstone for that run. A completed run whose injection was given up (`_report_undelivered`) skips `mark_delivered` in the run loop, and the `subagent_injection_failed` handler notes its debt the same way. The parent's next turn settles the drained notices' debts through `settle_drained_subagent_notices`, whichever surface it starts on. A turn in the tab takes the queue where it builds its prompt (the `_pending_subagent_failures` drain in `_turn_build_prompt`, `dashboard/chat_turn/prompt_assembly.py`) and settles them only once the model has consumed that prompt (`_consumed_reported`, read in `_turn_settle_debts`). A tab turn that ends without its consumption reported (the provider died, the turn errored or was stopped, or a first empty response took its consumption back) puts the notices back at the front of the queue with their debt still owed; a verbatim replay of that prompt already carries their text, so the drain does not prepend them again and the replay settles them. A turn started in a channel conversation's own thread builds with a `tab_notices` list it owns (`ChannelTurns`, the Slack handler and transport turns, Telegram's turn engine): `build_message` puts the tab's queued notices ahead of the user's text, read through the dashboard's `tab_notices_for_session` (`queue_drain.read_tab_notices`), and they stay queued until the turn's own settle (`turn_bracket.rollback_skill_bodies(..., tab_notices=<that list>)`) reports it landed, which takes them off the queue and writes their debts. A turn that did not land leaves them queued and owed, and a rebuild of the same turn (a compaction replay) reads them again. Only those engines pass a list, and each settles only the call its own build put there, so no turn settles notices its prompt did not carry. The one settle no prompt carried is a queued conversation discard that lands: it takes the tab's notices and settles them, because they were for the conversation it dropped (`chat_turn.session_reset._consume_pending_reset`; [session.md](session.md), the `reset_conversation` consumer). `settle_queued_delivery` writes a carried record in place of the `delivered` mark, so a cut-off or failed orphan is not relabelled completed. A restart before the debt is settled leaves the folder to the next start, which announces the run once. Pinned by `test_subagent_undelivered_notice_restart.py`.

**A run a restart cut off continues on its own, by the rules chats resume by**
(`subagent_restart_resume.py`). `record_running_slots` (see
[learn-cron-dashboard](learn-cron-dashboard.md), "A stop records the chats it cuts")
also writes the runs it cuts to `<data home>/resume-subagents-after-restart.json`
(`{"ids", "kind": "restart"|"stop", "build"}`): started (`_exec_started` set), not
done, not stopped, with a parent, persistent memory mode. Two runs are left out
because continuing them would run work twice: one whose parent chat the same
record resumes (that chat's resumed turn repeats the `spawn_sub_agents` call that
never returned), and one with a live child of its own (the child is not kept across
the restart, and the run's conversation cannot find it). A stop that finds no run
leaves an earlier record alone. A run that still waits for its start approval is in no
record and no folder: the stop ends it (`subagent_manager/start_cards.py`) and tells its
chat (learn-cron-dashboard, "A stop of the gateway closes the open cards").
`close_all()` cuts a run on its own process;
a run on its parent's shared runtime, whose kill its tenancy refuses, is cut by
`cancel_all()`. The shutdown runs the two together, and an in-process restart runs
`cancel_all()` once its sessions are closed (see
[learn-cron-dashboard](learn-cron-dashboard.md), "A planned restart stops the
sub-agent runs after the sessions close"). Either way a run under an open tab is
left for this sweep with no tombstone. The next start's `_reconcile_orphans` takes the
record once (`take_for_boot`: read, then deleted), after the notice hold is released, or at
once when there is no orphan. A stop while the notices are held therefore leaves the record,
and a run that stop cuts is recorded beside it, each judged by what cut it
(`write_record(owed=True)`): the runs this start still had to resume move to
`<data home>/resume-subagents-carried-over.json` as a restart's record that keeps their
time, and the stop's own runs take the record's place. `take_record` takes both. The sweep resumes from it only what the
chats' record would, by the same function (`restart_resume.record_resumes`): a restart's record while it is 30 minutes old or less, a
stop's only when this start runs another build. A crash writes no record; the sweep
builds one itself when it can prove the crash (below). After the
notice hold is released, each recorded orphan goes to `resume_and_settle` before
its notice. `resume_orphan` refuses a run whose result is whole, one that ended
before the stop and is owed its report (`tombstone.cleared.json`, the shutdown
drain's mark), one whose parent is not in `dashboard_surfaced_keys()` (a restored
tab; a nested run's parent is `subagent:<id>`), on a shared crew that
enforces admission (no request to admit the resumed run under), whose conversation
is not resumable by `session_files_resumable`, or whose conversation was resumed
`MAX_AUTOMATIC_RESUMES` (2) times in the last day
(`<data home>/subagent-restart-resumes.json`, written BEFORE the dispatch, so a
crash in between spends the attempt). A refused or failed resume gets the notice
above, hint included. `resume_orphan` passes the cut run's positive `max_turns` to
`continue_conversation_async`. If a restart cut off a continuation, it resumes the
owner's conversation with the cut run's own launch settings (`_settings_from`):
model, reasoning effort, agent, context groups, delegation, backend, depth,
silence, memory identity and working folder all come from the cut run's record,
and the owner names only the conversation to load and the resume cap. The `spawn_continue` path loads the session with every turn and tool result it had,
so a finished tool call is not replayed, and `RESUME_TASK` tells the run that the
call the restart landed in may not have finished. A tool that needs approval asks
again through the same gate. The person is shown nothing: only the parent agent
is told, on the channel an orphan notice takes to it (`resumed_notice`, through
`_try_inject_orphan_notification(..., visible=False)`, which queues it on
`_pending_subagent_failures` with no transcript row, no owner DM and no
notification), that the run continues under its new id, so it tracks that id
and does not start the work again. The count and the old run's tombstone,
`recovery_action: "resumed"`, `resumed_as: <new id>`, reach no person: they are in
the API, the logs and the agent's own `spawn_status` reads. `GET /api/spawn/{id}` for the old id carries `resumed_as`, and `spawn_status` on it
answers with the notice's own two lines (`resumed_lines`) in place of the
`[ENDED WITH ERROR · …]` header, so an agent that reads the old id later still
tracks the new one. Pinned by `test_spawn_status_resumed_run.py`. `GET /api/spawn`
carries the same `resumed_as` on the old id's durable row (`_panel_record` reads it
from the tombstone it already opened), and `spawn_list` shows that row as
`[continues as <new id>]` with no error. Pinned by `test_spawn_list_resumed_run.py`. Known
limits: a backend that writes a turn to disk only when it ends (the fake ACP
backend in resume mode) leaves a first turn cut mid-way unresumable, so that run
gets the notice; the old run's task-queue row still settles `unknown_side_effect`
under the queue's own rule; a continued run that is admitted and then fails to load
its session reports that failure instead of the notice. Pinned by
`test_subagent_restart_resume.py`.

**After an unplanned exit the cut runs continue too, and an idle parent chat is woken**
(`subagent_crash_resume.py`, `dashboard/crash_wake.py`). A crash records nothing, so the
start reads how the last gateway ended (`crash_marks.unclean_exit_proven`, read once
per process by `crashed_boot_id`, first by whichever of the boot sweep or the watchdog
setup asks, before the watchdog's dump sweep removes the dumps that could decide). Each
start's crash dump is its boot id, and three markers sit beside it, removed with it:
`.clean` (an orderly exit), `.stopping` (a planned exit began: the first step of
`exit_path._shutdown`, of the force exit on a second Ctrl+C, of an in-place restart or
update and of Slack's `/restart`, before any record is written) and `.restored` (this
start's restore ended: the chats' records taken, the boot sweep done and the stop's wake
record dropped, `restore_step_ended`). Only the newest dump that is not the running
gateway's own decides. It proves a crash only with no `.clean` and no `.stopping` (one it
cannot read counts as there), an owner confirmed dead (alive or unknown answers no crash,
never an older dump), a `.restored`, and an `alarm-due=` heartbeat at most 30 minutes old
(`restart_resume._INTENT_MAX_AGE_SECS`); the proof is that dump's name. One crash proves
once: `crashed_boot_id` creates `.used` beside that dump (`O_EXCL`) before it answers, and
a `.used` already there, or one it cannot write, answers no crash, so a later start that
finds the same dump again (the next start's dump swept or never opened) acts on none of
it, and the dump rotation keeps a dump whose `.used` is at most 30 minutes old, so a start
racing it cannot claim it again. A dump that a later start finished starting after
(`later_boot_reached_healthy`, and not the dump's own start) is no crash either: a start
that passed it over left no `.used`. `unexplained_exits` reads none of these markers, so `kirocrew doctor` still lists
the crash. An unset heartbeat is no proof, and any error answers no crash. So a planned exit killed on its way, a crash followed by long downtime, or a
start that crashed before its own restore ended (it may hold the last stop's records half
acted on) takes no crash path: the next start follows the records left, as after a
planned restart, and the runs get notices only. Each run records the start that ran it
(`boot` in its `state.json`, written with its session by `persist_spawn_records`; a
continued run is a new run, so it records its own start). When the crash holds, the
sweep adds to the planned record's runs the orphans the crashed start ran (`boot` equal
to the proof; a run of an earlier start, or of a build that records none, gets its notice
only) that the
planned path would have recorded, judged from their saved state (`crash_set`): a session
id (execution started), a parent, persistent memory, and no other orphan whose parent is
this run (`subagent:<id>` or its conversation key). Every other refusal (a whole result,
a closed chat, admission, a conversation not on disk, the 2-per-day cap) stays
`resume_orphan`'s. No chat is resumed by the boot, so unlike the planned path a run under
a chat the crash cut is continued too; that chat keeps its Resume button until a
continued run reports back. Until
`resume_orphan` has registered or refused each crash-set run of a chat, the chat's
Resume answers the `slot_subagents_running` 409 (`subagent_crash_resume.holds`, read by
`continue_slot_turn` both before and after its probe of the running runs), because a press in between would see nothing running and repeat
the spawn. The hold (`SubagentManager._crash_resume_hold`) is set first in the sweep,
before it ends leaked processes and before it waits for the tabs, released for each run as it is settled (`settle_cut_run`), and released
for every run left in the sweep's `finally` however it ends; a sweep with no crash sets
none. Once the notices are in, the sweep hands the parents a slot took a notice for to
`on_crash_wake` (`subagent_crash_resume.wake_parents`), which the gateway wires to
`crash_wake.schedule_crash_wakes`. Under Shared Crew admission nothing is woken. Otherwise
the wake entry of Resume all (`chat_resume_all.start_resume_all(wakes=...)`, under its
permit bound and its one-run 409; a Resume all in flight is followed, not raced) picks
the idle `dashboard:` parents holding notices whose own turn the exit did not cut
(`collect_wake_candidates`) and gives each ONE system turn through `wake_for_notices`.
A chat whose turn was cut is Resume's: a wake would run past that turn. Cut means the
newest turn is interrupted (`is_turn_interrupted`) or a turn a restart cut has only
wake-ups after it (`cut_turn.cut_turn_end`), both read by `crash_wake.own_turn_cut`.
The wake turn is refused for a remote tab, a tab not running its own session (a channel
or cron one), a turn in flight, a queue, a pause or a Resume all that still owes the
chat its stopped turn (`crew_pause.holds_automatic`), a person's Stop hold, a newest turn
that ended with the person's Stop card, a cut turn of its own (read again on the loaded
window), and no notice. It starts like a health notice's turn, an `automation_notice`
entry through the queue drain with a background start, so its prompt drains
`_pending_subagent_failures`. A wake run marks no chat as waiting (`waiting_names`), and
its outcome frame and the 409 a press gets while it runs carry `wake: true`: the
sidebar's press that met it waits for the wake's outcome frame (matched by its
`run_id`) and is then sent again by itself, as it is when its wait times out or the socket comes back; no other wait takes that frame. A chat is woken at most `MAX_CRASH_WAKES` (2) times a day (key
`wake:<session key>` in the same counts file, written BEFORE the dispatch), and that cap
is what bounds a turn that fails before it reads its prompt. A notice is woken for at
most twice (`_MAX_INJECT_ATTEMPTS`; key `wake-notice:<digest of its text>`, counted when
the woken turn ended with that notice still unread). The counts file is read and
written under one lock (`subagent_restart_resume._COUNTS_LOCK`), and an I/O error
reading it reads as spent. A cron, channel or sub-agent parent is never woken. Pinned by `test_crash_exit_proof.py`, `test_subagent_crash_resume.py` and
`test_crash_wake.py`.

### Tombstone Lifecycle

- Created on: process death without result, delivery failure, timeout, a stop (`cause` =
  `error` / `timeout` / `turn_limit` / `child_escalation_limit` / `cancelled` /
  `reaped` / `startup_timeout` / `start_queue_saturated` / `user_stop` /
  `parent_end` / `gateway_restart` / `refused` (a spawn refused before its row was
  claimed) / `queued_stop` (a queued run stopped before it started); `stage_cancel` tombstones from the retired
  chat Autopilot still read as cancelled), **and on
  successful delivery** (`cause="delivered"`, via `mark_delivered`) so `result.txt`
  is retained for the grace window instead of deleted immediately. The generic
  writer snapshots any non-empty session ID, provider, and CWD from readable
  state; live abnormal-exit values captured immediately after session acquisition
  (before resume validation and context construction) override that fallback.
  Cancel recovery can acquire multiple sessions under one run ID, so persistence
  atomically records complete per-session cleanup generations in an owner-only
  record below the file-gated `trust/` root, outside the agent-writable run folder.
  Every read and write first applies the repository's fail-loud owner-only directory
  restriction, including inheritable Windows DACLs, and re-locks an existing record
  because tightening its parent does not retrofit an older file ACL. Only a missing
  record reads as empty; I/O, parse, or schema failures propagate, so an append can
  never rewrite unreadable history as a fresh one-generation record. Prune catches
  those failures per tombstone and continues later entries without altering the
  corrupt record; shared-session setup logs them as best-effort and keeps the live
  handle instead of falling into dedicated fallback.
  Each generation also records the run's retention intent and continuation owner
  key before the later best-effort combined state update. Protected generation
  ownership is authoritative even when readable agent-writable state supplies an
  empty or conflicting key; only the referenced owner's current readable state
  decides retention. The generation `keep` value is a fallback when local state
  lacks that field. Session acquisition publishes the new generation
  synchronously in memory before submitting durable work, so executor
  saturation or cancellation cannot prevent a terminal tombstone from seeing it.
  The in-memory fallback is append-only; the worker deduplicates only while
  serializing the protected record off-loop and never replaces the live list, so
  an older writer cannot discard a concurrent recovery SID. On the dedicated arm,
  durable generation persistence follows the cancellation-drained provenance
  write; both dedicated and shared identity workers are shielded and fully drained
  before cancellation is re-raised, so restart cannot precede protected authority.
  Cancellation cannot skip required model fields, and the already-published
  memory record still feeds the terminal tombstone. Slow storage therefore cannot
  stall chat/heartbeat or hide a just-acquired session from a contending tombstone,
  and a transient SID1 generation-write failure cannot be lost when SID2 later
  succeeds. Shared-handle ownership and provider references are attached
  immediately after handle creation, before any cancellable persistence
  await, so force-reap always destroys the shared handle rather than resetting a
  nonexistent dedicated session. Identity persistence errors are logged without
  triggering dedicated fallback or abandoning the live handle. Event-loop tombstone snapshots are memory-only: they acquire the identity
  lock non-blocking and use already-published in-memory generations, never reading
  the protected durable record. Executor-owned prune independently merges that
  record after restart before cleanup. One sweep reads each run's protected record
  once, before the retention locks, and locks down the shared `trust` directories
  once (each run's own record directory and file before every read); every decision
  for that run merges that read with a fresh in-memory snapshot. The record's writer
  takes no retention lock and publishes each generation in memory first, so a
  generation landing after the read is still cleaned, and a folder deleted after
  the read is skipped rather than cleaned from the stale record. The protected
  record and in-memory fallback are evicted when prune or explicit folder deletion
  succeeds. Tombstones expose
  the latest identity in compatibility fields and snapshot the full list for
  diagnostics/restart hints, but those agent-folder fields cannot authorize
  provider deletion. Prune's deletion set comes only from the protected record
  and synchronous live gateway publication, and reclaims every trusted generation.
  Retention fallback selects a protected generation matching the current readable-state
  SID, or the latest protected generation when the SID is absent or mismatched;
  agent-writable state/tombstone SID and owner fields never select a victim identity
  or suppress trusted owner/`keep` metadata.
- For readable state, only a literal current `keep is True` is retained; strings
  such as `"false"` are non-retention rather than truthy policy. `true` preserves
  the identity folder for restart registry rebuild; release writes `false`,
  allowing prune to retry provider cleanup.
  Every completed plain run records `false`; a readable legacy/failed-write
  record with no key is treated as non-retained and prunes at the normal cutoff.
  Readable `true` always defers disk prune; release or the conversation TTL writes
  `false` and owns deletion. This arbitration is part of the cleanup fix rather
  than a separate retention feature: once durable identity makes provider files
  reachable, a stale `keep=False` prune racing a continuation promotion could
  destroy the newly reachable resume material. Within the single gateway process,
  promotion and prune arbitrate under per-agent short-held state transactions.
  When a continuation tombstone points at an original owner, prune pre-resolves
  that owner and acquires both per-agent locks in stable order, then re-reads under
  lock; unrelated agents never contend. Promotion writes `true` before that locked
  read, or prune keeps arbitration through provider cleanup and folder removal so a
  later promotion returns retryable instead of racing deletion. On the event loop,
  promotion probes arbitration and the per-agent off-loop-writer lock non-blocking.
  Contention returns retryable `conversation_busy`, so a later retry writes
  `keep=True` only after every older writer completes.
- **A finished KAS shared run holds its conversation until its session leaves
  the parent's process.** `done` is set before the run's `finally` sends
  `session/close` there, and a continuation (always `keep`, so a dedicated
  process) loads the same id; KAS refuses every turn of a session another live
  process has loaded (`SessionHeldElsewhereError`). So `_conversation_busy` also
  answers a `done` run on a KAS parent's process while its task or teardown gate
  is live (`ContinuationCoordinator._shared_close_pending`), with
  `conversation_busy: run X is still closing its session`. The async
  continuation first waits for that close, bounded by `_SHARED_CLOSE_WAIT_SECS`
  (15 s), so a parent continuing as the completion lands starts normally. A
  close the parent's runtime still lists in `_unconfirmed_teardowns` is judged
  on that path alone (`_await_shared_close`): a close the host finished after
  Crew's request timed out is never re-answered on its own, so the continuation
  sends it once more (`evict_session`) and refuses with `conversation_busy: run
  X is still closing its session on the parent's process` unless that answer
  confirms it. The answer, not the transport's liveness, decides: a stdin stall
  marks the transport dead while the child still runs, and `evict_session`
  confirms a dead transport only when the process exited and its whole tree is
  confirmed dead. `_conversation_busy` does not count an unconfirmed close, so
  `release_conversation`, the TTL sweep and `claim_retry` are never held by
  one. Dedicated and non-KAS runs are unaffected. Pinned by
  `test_shared_kas_child_lifecycle.py`.
- **A resume entry never holds a conversation.** `_conversation_busy`'s `_queue`
  scan matches UNSTARTED entries only. A `_resume_id` entry carries no
  `conversation_key`, so its synthetic key is the RUN's id — which IS the
  conversation id of a first-generation continuable run. While that run is live
  the `_agents` scan answers first, so the case that reaches the queue branch is
  an entry whose run has ENDED: only `_await_lane_resume`'s give-up arm withdraws
  one, the queued-stop path deliberately leaves it alone (dropping it published a
  "never started" terminal over a live run), and the pump returns above its
  resume loop whenever no slot is free — so under a full pool the entry outlives
  its run indefinitely. Counted, it answered
  `conversation_busy: run X is in flight — use spawn_steer` for a run that is
  done (and `spawn_steer` then answers `not_running`, a dead end), refused
  `release_conversation`, and made the TTL sweep refresh `last_used` on a
  conversation nothing holds, so its session files were never deleted. Pinned by
  `test_subagent_continuable_runs.py::test_a_stale_resume_entry_does_not_hold_a_conversation`,
  which also pins that an UNSTARTED entry on the same conversation still holds it.
  A continuation the gate deferred is held by the task store alone (no `_agents`
  record, no `_queue` entry), so `release_conversation_async` also reads the
  store's unstarted rows off the loop (`taskq_conversation_pending_id_async`) and
  answers `conversation_busy: run X is in flight` for one whose `conversation_key`
  names it, and `conversation_busy` too while the store cannot be read. The read
  leaves out only live runs, and the conversation is held while it awaits, so a
  continuation arriving then is refused rather than released; the TTL sweep
  refreshes a conversation such a row holds (`test_spawn_release_queued.py`).
  Off-loop promotion lets `update_state` acquire that non-reentrant writer lock
  normally, avoiding self-deadlock while preserving serialization.
  Transient persistence errors likewise return retryable without dispatch. Retry
  restores the exact pre-attempt SessionManager and TTL-registry ownership; an
  already-retained conversation is never unmarked. The facade returns the result
  directly, so concurrent callers carry independent outcomes without a hidden
  clear/call/read side channel. A process crash leaves no half-committed claim
  format: the next prune re-reads the current owner state under arbitration.
  If state and a rewritten tombstone both lack a top-level SID, prune derives
  retention and owner from the latest valid durable cleanup generation instead of
  treating the record as non-retained. Provider cleanup runs before lock release;
  folder and protected-record removal follow only when every trusted generation
  reports success or is left to another run folder. Every run of a continued conversation records
  one session, which a continue of any run whose folder is left resumes, so a session another
  folder's protected record (or this process's publication) names in the same store is left to
  that folder, and the last folder recording it cleans it; folders are listed afresh per decision
  and count only if still there once read. The store is where the provider keeps the session:
  kiro-cli and KAS each have one, so the provider names it; Claude Code files a session per
  project directory, spelled from the run's cwd (`claude_project_dir_name`); Codex under the
  run's recorded `codex_home`, matched by the directory it resolves to, so a link to the same home
  is the same store. One id in another store is another session and holds nothing. An
  ended run also counts, in any store, by a session only its `state.json` names, which its own
  cleanup cannot delete. Inside its retry window a folder whose record names all its sessions stays whole while
  one is held only by such runs, or by a holder whose record cannot be read or lacks a session
  its run published. `spawn_release`, and the idle conversation sweep, which releases through it,
  ask the same question of every folder but the released run's own: while any holds the session
  by any of those holders, which is so for a conversation continued at least once, the release
  deletes nothing and answers `not_disposed`, a continue of a run whose folder records it still
  resumes it, and the delete moves to the prune of the last folder recording it. kiro-cli, Claude Code and Codex
  are the supported providers; a Claude
  run's cleanup deletes Claude Code's own store at the generation's recorded cwd
  (`agent_sdk/claude_transcripts.py`), and a missing cwd counts as not done. The same
  route answers `spawn_release`, whose disk half reads that cwd from the trusted
  cleanup record, so a Claude release no other folder holds answers `released` rather than
  `not_disposed`. A Codex run's cleanup deletes every rollout file for the thread
  under the `CODEX_HOME` its child ran with (`agent_sdk/codex_transcripts.py`). A
  run on the shared runtime takes its parent's `extra_env`, which can set that
  variable, so the generation records the resolved root as `codex_home` at spawn and
  the prune and `spawn_release` delete under it. A Codex generation without
  `codex_home`, a refused delete or a failed delete answers not done, and a release
  then answers `not_disposed`. A KAS run's session record belongs to the KAS
  engine, so its cleanup queues the id in `released_sessions` (delay 0) and is
  done once that entry is written; the next cleanup tick sends
  `_kiro/session/delete` while KAS is the chat backend. An id the entry refuses
  (`..`, a `/`), a write error, or a sandboxed process answers not done.
  Only the prune queues it, by the holder rule above; a `spawn_release` of a KAS conversation queues
  nothing and answers `not_disposed`, because a continue may still resume the
  session until the prune queues it.
  Unsupported providers and transient deletion
  failures preserve
  both retry surfaces for later sweeps, capped at 90 days so a permanently missing
  cleanup route cannot accumulate private run folders forever. Inside that window the
  session the folder's `state.json` names, the one a continue resumes, is cleaned last
  and the first failure stops the rest, so a folder kept for another try still has it;
  past the window every session is still tried and the folder goes. A sweep does not
  evaluate such a run again while nothing about it changed: for a run that is its
  own retention owner, `prune_stale_tombstones` remembers two verdicts, "no trusted
  cleanup identity exists yet" and "every transcript belongs to a provider with no
  cleanup route", each with what it was read from (inode, size and modification
  time of the tombstone, the state and the protected record, plus the identities
  published in this process). While those are equal and the 90-day window is open
  the run costs three stats; a change to any of them, or the window ending,
  evaluates it in full. A failure on a provider that has a route is not
  remembered and is tried on every sweep. The table (`_UNRECLAIMABLE_MEMO`) is
  process memory only, so a restarted gateway evaluates every run once. A run a
  full evaluation found still inside its window is skipped the same way
  (`_NOT_DUE_MEMO`): the sweep keeps the tombstone's inode, size and modification
  time, sampled before that read, with the death time and whether the cause is
  `delivered`, and skips the run while the tombstone is unchanged and the death
  time is later than THIS sweep's cutoff for that cause. The cutoff is recomputed
  every sweep, so a shortened window applies on the next one; a rewritten
  tombstone evaluates the run in full and a missing one drops its entry; that
  table is process memory too, and the first sweep after a restart reads every
  tombstone. The holder check keeps each run's sessions the same way (`_RUN_SESSIONS`): it samples
  a live run at each holder decision and an ended one (it gains no session) once a sweep, with its
  `state.json`; it rereads a record whose read failed or whose sample changed. A legacy SID present
  only in agent-folder state/tombstone likewise preserves the folder inside the
  90-day window: it cannot authorize deletion, but the lookup gives a later trusted
  migration time to reclaim the transcript. At the hard ceiling, only the run
  folder and protected metadata are reaped; untrusted identity is never used for
  provider-file deletion. Restart registry rebuild likewise accepts only literal
  `keep is True`, requires the state SID and conversation owner to match a
  protected/live generation, and sources provider/CWD from that trusted record;
  agent-folder state cannot seed a victim SID into the later TTL release path. An
  explicitly injected noncanonical state reader is an application-owned trusted
  seam; the canonical disk reader never takes that compatibility fallback.
  A continuation follows its original conversation's
  readable `keep` value directly: `false` or a missing key is non-retention, while
  unreadable owner state receives the bounded grace below instead of inheriting
  the continuation's stale local `true`. Registry rebuild, prune, and TTL sweep
  share `subagent_id_from_conversation_key`; malformed keys are dropped per entry
  so one corrupt record cannot abort later cleanup.
- Pruned by reaper: `delivered` tombstones after `agent.subagent_result_ttl_secs`
  (default 1h); all other tombstones after 7 days. `prune_stale_tombstones` takes
  a per-cause cutoff for this and treats timestamps exactly at the cutoff as
  eligible, avoiding platform clock-resolution gaps. Tombstone `died` must be numeric, positive, and
  non-future; string, NaN, infinity, future, and oversized values fall back to the
  validated tombstone-file mtime, or the current sweep time when no valid bounded
  time exists. That final fallback preserves unknown-retention grace across wall-clock
  rollback instead of making the record immediately eligible.
  Missing, malformed, deeply nested, or non-object tombstones are skipped for that
  entry without aborting later entries in the sweep.
  Missing, malformed, deeply nested, Unicode-invalid, or non-object `state.json`
  is unreadable. An acquisition-time `keep=false` generation remains unknown in
  this branch because a later promotion may have landed only in the now-unreadable
  state; only `keep=true` may collapse uncertainty, since it can only preserve data.
  A tombstone with a SID publishes only a SID-less in-memory retention hint, so the
  SessionManager file-deletion exemption performs no tombstone read on the gateway
  event loop without laundering agent-folder identity into provider-deletion
  authority; the executor-owned restart scan
  rehydrates that hint from durable tombstones before registry rebuild completes.
  A readable legacy continuation whose owner
  state is unreadable uses its resolved local-state SID for the same bounded
  protection, even when its pre-upgrade tombstone has no SID. A malformed
  continuation owner ID is likewise bounded as unknown retention for that entry;
  it cannot abort processing of later tombstones. At the cutoff, unknown intent receives one extra 24-hour grace anchored on tombstone death time;
  after that bounded window, trusted cleanup-generation metadata drives best-effort
  provider cleanup while tombstone metadata drives folder removal eligibility.
- `spawn_status` falls back to persistence layer for completed/tombstoned agents,
  reading the retained `result.txt` (and honoring offset/limit/grep). New terminal
  records also return `elapsed` and `credits`; legacy records omit both.

### What a finished run keeps in memory

A finished run's record stays in `SubagentManager._agents` until
`context_management.evict_completed_agents`, called at each run's end, drops the oldest
of its class past a bound:

| Class | Bound |
|---|---|
| Finished runs | `MAX_RETAINED_AGENTS` (50) |
| Failed runs no retry or continuation took | `MAX_RETAINED_FAILED` (50); one whose retry or continuation is still starting counts and is never dropped |
| Either, while the turn that spawned the run is still open (`ParentTurnLedger.awaits`) | `MAX_RETAINED_AWAITED` (512) |

The last row exists for `spawn_sub_agents`. The spawning turn reads each child done on its
live record and then marks it collected there. A record dropped in between has its result
told a second time. Dropped before the read, the run is read from disk, where a completed
one has its whole answer (`state.json` `result_complete`, `result.txt`) but no tombstone:
the tombstone is written when the answer is delivered, and the answer is delivered to the
very turn that is waiting. So the disk answer of `GET /api/spawn/{id}` also reads a run as
`completed` when it has no recorded ending and its result is whole
(`subagent_persistence.result_is_whole`); read as still running, it would hold the parent
until `max_wait`. The panel's record of that folder (`_panel_record`) reads it the same way,
so the list does not leave the run out until the delivery. Pinned by
`test_context_management.py`
(`test_a_run_its_spawning_turn_still_waits_for_is_not_evicted` and the three after it),
`test_handlers_messaging_coverage.py`
(`test_disk_fallback_takes_a_whole_answer_for_an_ending`) and
`test_subagent_panel_durable_replay_records.py`
(`test_a_whole_answer_is_an_ending_before_its_delivery_is_recorded`).

### MCP Tool: `spawn_status`

Retrieves live status and a redacted partial transcript for a running subagent, or
the retained full transcript for a completed subagent. The completion event carries
a **summary + the `result_path`** whenever the completion copy was truncated
(`result_truncated`), so the parent reads the full transcript
on demand instead of re-running the subagent. A run that FINISHED with an error
(`done` is True with an `error` set, such as a timed-out or reaped run that kept
partial output) returns that retained output under an `[ENDED WITH ERROR · <reason>]`
header, the reason passed through the exfiltration-URL and credential redaction; a
non-finished error (a failed lookup or a transport error) still returns the error
line alone. A run that was stopped cleanly (`stopped` true, `error` unset)
returns its retained output under a `[STOPPED · ...]` header in the completion
event's words (`subagent_ending.STOPPED_BEFORE_COMPLETING`, or
`STOPPED_AS_IT_FINISHED` when `answer_finished` is true), and `spawn_list` lists it
as `[stopped]` (`[stopped as it finished its answer]`) rather than `[done]`. A run
whose start card a person rejected (`start_rejected`) carries `START_REJECTED_NOTE`
there instead, and `spawn_list` lists it as `[stopped: the person rejected its start]` with
that note on the next line. The `spawn_sub_agents` audit row counts stopped children apart
(`stopped`), and a call with one is `partial`, not `completed`. A stop
that fell short (its kill failed) carries that text in `error`, so it reads as
`[ENDED WITH ERROR · ...]` above and `spawn_list` lists it as `[done]` with its error.

For a running in-memory record, `GET /api/spawn/{id}` keeps `done: false` and
returns the manager's bounded `streaming_text` as `result` alongside `turns`,
`last_tool`, `elapsed`, present-only `thinking` (the run's redacted reasoning so far,
outside the `offset`/`limit`/`grep` view, so a paged read carries it whole) and
present-only `awaiting_approval`; `spawn_status` does not show `thinking`. The tool branches on
`done` alone, so there is no separate running flag. `turns` counts permission-gated
turns charged against the run's turn budget, not tool invocations (auto-allowed
tool calls bump `tool_count`, not `turns`). Redaction runs before optional line
paging, so the response never exposes an unredacted partial and
`offset`/`limit`/`grep` work in both running and completed states. The partial
transcript is a live view that grows (and past the manager's bound is
truncated from the front), so line offsets can shift between polls and
`offset`/`limit` paging is best-effort until completion. The MCP tool labels this
output with a `RUNNING` header — or `AWAITING-APPROVAL` in its place when
`awaiting_approval` is present, because that flag means the run is parked on the
spawn gate with no process and no turn, the state `spawn_list` renders as
`awaiting-approval` and the CLI waiter reports as "approve it ... to start this
run"; when no text chunk has arrived, it says that explicitly instead of
rendering the completed-empty sentinel `_No result._`, and for the
awaiting-approval case it says to approve the run in the dashboard (Approvals) to
start it rather than promising a transcript with the completion event.

**An accepted spawn that has not started is `queued`, not "not found".** The gate
may defer a spawn (memory floor, macOS memory pressure) or queue it
for a slot, and until the pump claims and registers it, its only record is a
window entry or a task-store row. It has no `SubagentInfo` and no run folder.
"Accepted, no run yet" has ONE definition, shared by the by-id read, the listing
and the queued count (`taskq_overflow`, which every pending-work guard, the fire
gate and the depth chip read): a claimable row, or an `admitted` one (a claim in
flight, or one retained across a store outage), that no live run in this process
is registered for (`_live_run_ids`). `SubagentManager.queued_run_async(id)` /
`queued_runs_async(parent, app=)` read the store and the window, and:

- `GET /api/spawn/{id}` answers such an id, before its persistence fallback, with
  `{"id", "task", "done": false, "status": "queued", "queued": true, "agent",
  "started", "elapsed", "reason"?, "reason_detail"?, "resuming"?,
  "resuming_reason"?}` (`status` matches the accept answer, `queued` is what the
  poll loops read). When the task store cannot be read and the window has no
  entry for the id, "not queued" is unknowable, so the status, steer and retry
  routes and the ownership check answer `503 taskq_unavailable` (retryable),
  never a definitive 404. A row this build cannot model (an unknown state, kind
  or side-effect class) reads as that same outage, with a WARNING naming it. `started` is the
  row's accept time. `reason` is the parent's current wait kind (per parent, last
  writer wins, as on `subagent_queued`), and `reason_detail` is the gate's
  sentence from the row's latest `deferred` event while that deferral is in force
  AND newer than the row's last claim or transition (one batched event read per
  page). An entry with no durable row has no event to read, so its
  `reason_detail` is the sentence the gate kept on its memory wait record
  (`MemoryWait.detail`) while the entry is still parked (its
  `MEMORY_WAIT_UNTIL_KEY` stamp is ahead, the twin of a row's `next_run_at`),
  and empty otherwise. A row that already ran — `recovering` after a restart, or `retry_wait`
  with attempts — reports `resuming: true` with `resuming_reason`
  (`gateway_restart` / `retry`) instead, and no tool calls it "not started". The
  ownership check (`_spawn_scope_refusal`) takes the row's session key as the
  parent and keeps its lookup on the request for the handler. A run the pump
  registers while that lookup awaits is answered from the registry, and the
  persistence fallback answers `done: true` only for a recorded ending (a
  tombstone); a folder with none is not done. `POST .../steer` and
  `POST .../retry` on a queued id answer `409 queued_not_started`. A row the
  pump refuses at drain time (its re-check of memory mode, execution, cwd or
  governance) is failed in the store and registered as a terminal record with
  the refusal as its error, so the next poll reads the failure, not a 404.
- `GET /api/spawn?queued=1` lists them under their own `queued` key, present
  only when non-empty and bounded by the same caller scope and app claim as the
  run rows (the app filter runs inside the store read, before its cap), each row
  audited like the persisted half (`queued_app_mismatch` /
  `queued_scope_mismatch` denials, an allow per listed row). Without the flag the
  route does not touch the task store: only the spawn tools read the half, not
  the dashboard's pollers. The queued half is read BEFORE the live registry, so a
  run that registers between the two is listed live rather than in neither;
  each id is listed once — live over queued, queued over a persisted record. It
  is a page of the oldest `QUEUED_LISTING_CAP` store rows, and a cut-off page or
  an unreadable store carries `queued_truncated: true` (the bridge logs the
  transition once), because a tail read as complete says accepted spawns were
  never accepted. They are kept out of `agents` because every reader of that
  list takes a not-done entry for a run in progress.
- The `spawn_status` tool prints `[QUEUED · <elapsed>]` with the reason and a
  note not to spawn the run again; `spawn_list` (and `kirocrew spawn list`)
  prints each with why it waits and says when the list is partial. `spawn_list`
  says `No subagents running.`, and `kirocrew spawn list` says
  `No subagents started from the CLI. ...`, each only when nothing it may list
  runs AND nothing is queued.
- A blocking `spawn_sub_agents` that collects a member inline whose announce had
  already queued on the slot (its delivery timed out waiting on the tool's turn)
  has that queued announce removed and its delivery marks settled at the landed
  release of the turn that received it (`_settle_inline`), and keeps its id out
  of `_subagents_inline_collected`. That set takes only ids the gateway knows,
  each at most `_COLLECTED_ID_MAX_LEN` long, and at most `_COLLECTED_IDS_CAP` in
  total, since only a matching completion evicts one.

The full transcript stays in `~/.kiro/crew/subagents/<id>/result.txt` for a
**retention grace window** after delivery — on success the folder is *not*
deleted immediately; `mark_delivered` writes a `cause="delivered"` tombstone and
the reaper prunes it after `agent.subagent_result_ttl_secs` (default 3600s / 1h).
This fixes the prior day-1 bug where `delete_agent_folder` ran immediately on
delivery, so a later `spawn_status` found no file and silently fell back to the
truncated in-memory `info.result` ("truncated at the same place").

Parameters:
- `agent_id` (str, required): subagent ID from the completion event (alnum, max 64 chars)
- `offset` (int, optional, 0–`SPAWN_STATUS_OFFSET_MAX`): 0-based start line for a paged read (line-oriented, like reading code)
- `limit` (int, optional, 0–`SPAWN_STATUS_LIMIT_MAX`): max lines to return. 0 or omitted returns the full transcript when `offset` and `grep` are unset, otherwise up to `SPAWN_STATUS_LIMIT_MAX` lines.
- `grep` (str, optional): case-insensitive regex; return only matching transcript lines (offset/limit then apply to the matches). The match runs in a child process the gateway kills after `grep_lines.GREP_TIMEOUT_SECS` (5 s), because a thread holds the GIL for a whole `re` search and would stall the event loop; a match past the bound returns an empty view with `grep_error` "grep timed out; try a simpler pattern", as an invalid regex returns `invalid grep regex: ...`.

When any of `offset`/`limit`/`grep` is set, the `/api/spawn/{id}` response
includes a `result_meta` block (`total_lines`, `matched_lines`, `offset`,
`returned_lines`, `has_more`) and the tool output is prefixed with a one-line
continuation header (`showing lines X-Y of N | more available — call again with
offset=Y`). With no paging params the full-transcript contract is unchanged. The
line split + regex run via `asyncio.to_thread` so a pathological pattern never
stalls the event loop.

When positive terminal credits were recorded, the MCP tool prefixes the full transcript
with `[usage: <credits> credits · <elapsed>]`; paged responses include the same
fact in their existing continuation header. Error responses also carry this
prefix when terminal usage is available. Historical records without both fields
keep their previous byte shape. Zero credits produce an elapsed-only usage
prefix because zero can mean billing was not reported. Elapsed time switches to
minutes and seconds at 60 seconds. Credit precision matches the dashboard: two
decimals below 10 credits, one decimal at or above 10.

### Completion Event Truncation Modes

The character cap and which end of the transcript to keep are both
configurable. Defaults preserve original behavior — opt-in to the others
when a particular agent style benefits from the change.

When truncation drops content (`SubagentInfo.result_truncated`), the completion
event is not a raw truncated blob: it carries a **first+last-words preview + the
`result_path`** (via `context_management.summarize_result`) so the parent reads
the full transcript on demand (read / grep / `spawn_status`) instead of
re-running the subagent. It is gated on `result_truncated`, so small results
still inline in full.

| Config key | Values | Default | Effect |
|------------|--------|---------|--------|
| `agent.completion_keep` | `head` / `tail` / `both` | `head` | Which end of the transcript to keep when the cap is exceeded |
| `agent.completion_keep_chars` | int (`0` disables truncation) | `3000` | Character cap applied after `completion_keep` |

The helper `apply_completion_keep(text, mode, max_chars)` lives in
`context_management.py`. `head` is identical to the earlier
behavior. `tail` is appropriate for agents that summarize at the end
(developer/reviewer/on-call). `both` keeps roughly half the budget at
each end with a middle elision marker.

Unknown `agent.completion_keep` values cause `kirocrew gateway` to fail
at startup via `_validated_completion_keep` in `config/sections_agent_fields.py`. The
dashboard PATCH endpoint enforces the same enum via
`_EDITABLE_CONFIG["agent.completion_keep"]`.

The values are threaded into `SubagentManager.__init__` from
`slack/gateway_runtime/subagent_wiring.py` (`completion_keep=`, `completion_keep_chars=` constructor
kwargs sourced from `cfg.agent.*`), and a later write to either field is
adopted live by `reconfigure` through `update_completion_keep`. User-facing docs:
[`src/kiro_crew/docs/configuration.md`](../../../src/kiro_crew/docs/configuration.md),
[`src/kiro_crew/docs/subagents.md`](../../../src/kiro_crew/docs/subagents.md),
[`src/kiro_crew/docs/troubleshooting.md`](../../../src/kiro_crew/docs/troubleshooting.md).

### Dashboard API: `POST /api/spawn`

The spawn routes are composed into `dashboard/handlers/messaging.py`, which stays
their import path. Admission and continue live in `dashboard/messaging_api/spawn.py`,
the run controls and their session fence (`_spawn_scope_refusal`) in
`run_control.py`, and the status and list views in `run_views.py`, beside it.

**`GET /api/spawn/{id}` can wait for the run to end.** `wait_secs` (0..8, the
bound `/resume` uses) holds the answer for a live, unfinished run until it ends
or the bound passes, then answers exactly as a plain read does; for such a run
a value that is not a finite, non-negative number is a `400` coded
`invalid_wait_secs`. A run with no live record (queued, or read from disk) and
a finished run are answered at once, whatever `wait_secs` says, as `/resume`
answers a run it does not hold. The wake-up has ONE owner: a write of True to
`SubagentInfo.done` calls the run's waiters (`_DoneFlag.__set__`,
`subagent_parts/run_record.py`), and the route waits through `wait_done(info,
timeout)`. Every ending writes that field (the run loop, a stop, the reaper, a
refusal, on whichever thread), so no flip site signals anything itself and a new
one cannot forget to. The wake-up is on the write, which happens once per run,
and never on the read: admission reads `done` for every registered run on every
admission (`_live_run_ids`, the fairness scans, `_startup_population`). So
`_DoneFlag` defines `__set__` and no `__get__`: the value lives on the instance,
a read is served from there and runs no code, and no other field's write is
touched. `test/test_subagent_done_flag_read.py` pins all three by counting calls. The hold comes before the handler's `done` read, so that
read still shares a step with the parent-turn read beside it. A caller that waits
for a run (`spawn_sub_agents`, a blocking `kirocrew spawn run`) uses this read
instead of an interval of its own, and keeps its interval only for a read that
came back early.

A caller of the global `GET /api/spawn` list reads its `{"agents": [...]}`
envelope; the list does not go through the parent-scoped
`running_agents_for(parent_key)`, so both dedicated and shared-process children
are listed.

Crew binding resolution and inherited memory lookup for persisted parent runs
execute off the gateway event loop. Unavailable member memory remains a typed
refusal before any child provider is allocated.

Request: `{"task": "..."}`
Response: `{"id": "abc123", "task": "...", "status": "spawned", "parent_work_supported": false}`
Errors: 400 (missing task), 429 (capacity reached), 503 (subagents not available)

**Typed rejections.** A rejection raised INSIDE `spawn()` answers 400 with a
machine-readable `code` beside the advisory `error` prose (plus `counted: true` —
see Wave liveness above): `agent_not_found` for a named-but-unknown agent,
`agent_not_available` for a target the parent agent spec's
`toolsSettings.subagent.availableAgents` forbids (§ Parent agent spec allowlist),
`agent_internal` for one of Kiro Crew's own generated specs (§ Kiro Crew's own
generated specs are not sub-agents),
`spawn_rejected` for every other kind (empty task, low memory, cwd refusal,
governance). `code` is the contract and `error` is advisory (RFC 9457 3.1.3),
which is what lets the refusal sentence be reworded without breaking a client.
The identifiers are minted AT the decision — `subagent.AGENT_NOT_FOUND_CODE`
and `subagent.AGENT_INTERNAL_CODE`, returned by `_validate_agent`, and
`subagent.AGENT_NOT_AVAILABLE_CODE`, set by the gate — carried on `SubagentInfo.error_code`, and
forwarded by the handler without being respelled there, so each value has exactly
one spelling in the tree.

**Stopped before it started.** A row `spawn()` accepted whose claim the store then
refuses because the run was stopped while it waited (`CLAIM_REFUSED`) comes back as a
terminal placeholder: `queued`, `done` and `user_stopped`, with no `error`. Nothing
runs and no card or completion event follows. `subagent_wait_reasons.stopped_before_start`
is the one test for that record; a live run stopped during its start is not `queued`
and keeps its id. Every surface that starts a run reads it: `POST /api/spawn`,
`POST /api/spawn/{id}/continue` and `POST /api/spawn/{id}/retry` answer `409` with
`code: "stopped_before_start"` instead of `status: "spawned"` (`POST /api/spawn`
adds `counted: true`, since the submission was counted, and the retry route releases
its claim, so the failed run stays retryable); the channel `spawn` command replies that
the subagent was stopped before it started; and the app spawn SDK raises `SpawnError`
instead of returning an id that never runs.

`spawn_run` switches on those codes for the wave short-circuit: once the
gateway has refused an agent name, the remaining members of a wave sharing it are
not re-posted. Fail-soft in both version directions — an old client still
text-matches the unchanged prose, and a new client against a gateway that sends
no `code` loses only the short-circuit (every member is dispatched and refused
individually) and never refuses a name the gateway would have accepted. That
asymmetry is why a missing code is safe here, and why a code is never used to
REJECT a spawn.

Bad JSON answers `400` coded `invalid_json`. The other request-validation errors
(missing task, bad `approval_mode` / `batch_id`), the 429 capacity answer and the
503 are prose-only today; converting
them is Track B work tracked by `error-code-baseline.json`.

Not yet true of the sibling endpoints: `POST /api/spawn/{id}/continue` and
`.../release` DO answer with a `code`, but they derive it by prefix-matching the
manager's prose (`info.error.startswith("conversation_busy")`), because
`continue_conversation` mints those two decisions as sentences rather than
returning an identifier. `SubagentInfo.error_code` is the carrier that would let
them be minted at the decision the way the unknown-agent refusal is; while they
are not, treat `conversation_busy` / `conversation_gone` as inferred, not
minted. One more consumer reconstructs the busy decision from prose
internally (`continuation`'s busy retry), so minting them at the decision has
to move that consumer too.

### Handler keywords (instant, no LLM)

User-typed `spawn <task>`, `bg <task>`, `spawn list`, `spawn status` are intercepted by the handler for instant execution.

## Session sharing (shared AcpRuntime)

When `agent.session_sharing` is enabled (default **on**) and the parent uses a
backend in `ACP_BACKENDS_SESSION_SHARING` (currently `kiro`, `codex` and `kas`; on
`kas` only a parent process that qualifies, below), subagents
open an additional ACP session on a **shared `AcpRuntime`** instead of spawning a
fresh process each. One process multiplexes the parent session plus all of its
subagents. Startup drops from ~3–5 s to ~200 ms and per-subagent memory from
about 0.55 GB to near-zero.

A KAS parent shares only when the engine its process was spawned on is at or
above `KAS_CHAT_SHARING_MIN_ENGINE` (`acp/kas_subagent_sharing.runtime_hosts_subagents`,
read off the process's harness: the bundle version, else the relay's). An older
engine pools one MCP server set per process by name, so a joining subagent would
answer the parent's Crew tool calls as itself (#17545); an unknown version also
keeps a process per run.

Decision + lifecycle:

- Whether a run shares is one decision, `_sharing_plan`, which `_run_inner` and
  admission pricing both read; its terms are listed under the *Shared* start price in
  [Memory guard: what must remain after the start](#memory-guard-what-must-remain-after-the-start).
- **A model does not by itself take a process.** A run started on a model
  (per-spawn `model`, `agent.role_models['subagent']`, or a `model.route` tier)
  shares when `_pinned_model_shares` (`subagent_parts/model_choice.py`) answers a
  real `True`, which needs both: the parent's backend runs each session of
  one process on its own model (`SessionCapabilities.takes_model_per_session`,
  membership in `ACP_BACKENDS_MODEL_PER_SESSION`: `kiro`, `codex` and `kas`), read off
  the parent's live provider and never inferred from which harness it is; and
  the start takes no reasoning effort from config (`resolve_session_effort`, the
  level the factory gives a start that names none). A level is applied when a
  process starts, never to a session that joins one, so an effort from any tier
  (per call, `agent.role_efforts['subagent']`, `agent.reasoning_effort`) keeps
  the dedicated process, except a per-call or role effort that process would
  drop (`effort_dropped` on the plan, resolved off the loop by the run and the
  receipt; the admission probe passes none and prices the start dedicated, as
  it does a possible AWS profile split). A pin another harness's catalog owns shares like any
  other: the shared start's selection (below) lets it defer to the next tier, as
  the dedicated start's factory does. Any answer that cannot be read is `False`.
  `_should_use_session_sharing` asks nothing about the model: the plan owns that
  term.
- **The shared session is put on that model by the function the dedicated start
  uses.** `_bind_shared_handle`, once the handle's ownership is published, calls
  `_apply_shared_start_model`: `info.requested_model` (what a dedicated start
  hands the provider factory as `model`) goes through the factory's own selection
  (`acp_effective_model`, for the backend the runtime serves) and then through
  `apply_configured_model` (`acp/session_handle_model_selection.py`), which the
  dedicated start (`_start_kiro_runtime_impl`) calls for its own first session.
  So scope, the entitlement withhold with its one forced revalidation, the
  spelling fold, `model_pin_refused` and the write itself are one definition for
  both arms ([model-selection](../common/model-selection.md)). An unpinned run
  sends nothing, as before. A write that fails leaves the session on the model it
  has and never fails the start or moves the run to a dedicated process. Pinned
  by `test_session_sharing.py` (`TestPinnedModelSharing`) and
  `test_start_model_apply.py`, whose one table of cases runs through both arms.
- `_create_shared_session()` resolves the parent's `AcpRuntime` via
  `_get_parent_runtime()` (falling back to `SessionManager.get_subagent_runtime()`
  — a companion runtime), calls `runtime.create_session()`, and wraps the handle
  in `AcpSessionProvider`. A parent marked to restart on the current sign-in
  (`is_retiring`) hosts no new session: `_create_shared_session()` checks before
  `create_session()`, and `turn_session._start_session` checks again once the session
  comes back, answered at once or adopted late (`_await_late_start`). A session it
  finds on the parent runtime the start was planned on, while the parent is marked or
  no longer on that runtime (its next turn replaced it), is shut down before any turn
  and `_create_shared_session()` runs once more, which opens it on the companion
  runtime or the parent's new one.
  At start, saved parent/root chat floors are restored and the child snapshots its
  parent's floor (`inherit_floor`); there is no live parent chain. After shared
  session creation and the bounded MCP wait, `refuse_below_floor` checks the
  returned client's runtime against the parent's floor. A lower requested mode
  with an unknown or insufficient applied tier raises `ChatBelowSandboxFloor`,
  saying to open a new chat and naming the required level. Only that returned session is
  closed; the host is not killed, replaced or retried. A governance-clamped
  sufficient runtime passes, as does a sufficient request with an unmeasured or
  `off` applied tier under the operator's opt-in. Dedicated starts pass through
  the allocator's same refusal gate. New companions request `session_tier` while
  preserving the ordinary environment and MCP copying. Run finalization forgets
  only unowned child cache entries, including a finished sub-agent parent's
  temporary snapshot; chat records remain. Continuations inherit again at start.
  `SubagentInfo._session_sharing` / `_shared_provider`
  record the shared path. That provider is outside the session registry, and
  the run's turn goes on after its parent's has ended, so when no registered
  turn is in flight the prevent-sleep poll's turn signal
  (`SessionManager.any_active_turn`) reads the running shared runs' providers
  (`running_shared_providers`), up to the first with a turn in flight: with
  `dashboard.prevent_sleep` on, it keeps the host awake as a dedicated run's
  turn does. Pinned by `test_prevent_sleep_shared_subagent_turn.py`.
- `runtime.create_session()` runs under the ACP `SessionStartGate`
  (`agent.session_start_concurrency`, see acp-client.md). `_create_shared_session`
  passes `on_gate_acquired` = `_gate_exit_reset(info)`, which at gate EXIT adds
  the wait to `info._start_queue_wait_ms` (the paused part of the start clock)
  and refreshes `last_activity`; its companion `on_gate_queued` =
  `_gate_wait_mark(info)` fires immediately before the wait for a permit begins
  and stamps `info._gate_wait_started`, and while that is set
  `_is_startup_stalled` reads the start clock as paused at that moment. So the
  startup deadline never counts time queued for a permit, however long the
  queue: time spent starting before the gate and after the permit counts; time
  queued does not. When the parent has no `AcpSessionProvider` runtime,
  `get_subagent_runtime` takes the same pair and pauses only its WAITS: the
  per-parent lock, behind a sibling spawning the runtime (queue name
  `START_QUEUE_COMPANION`), and this start's own spawn admission. The spawn's
  own work -- killing a dead runtime, the process spawn, `initialize`, the
  dead-runtime retry -- stays on the running clock, which the deadline budgets,
  so a companion spawn that hangs is reaped at the startup deadline rather than
  left to the queue cap. The paused total is capped (`_START_QUEUE_MAX_SECS`, above),
  and each queue's own holders finish within one start.
- **The dedicated-process path pauses at all three start queues.** Every
  `reasoning_effort` / `allowed_tools` / `bare` / `backend` spawn, and a `model`
  spawn the parent's runtime cannot serve, takes `get_or_create`,
  which waits at `SessionManager._start_sem`, then its provider's runtime spawn
  waits at the cold-start admission and its `create_session` at the same
  `SessionStartGate`; without the pause that queue time would be charged to the
  fixed startup deadline, and a wide model-pinned fan-out would reap healthy
  starts as `Failed to start within 120s` -- the strongest single mechanism
  behind the measured ~50% loss at 120 items, and later chats overtaking a
  queued start (acp-client.md § Session-start gate) would add to it.
  `_run_inner` passes `on_gate_queued` / `on_gate_acquired` into `get_or_create`,
  which fires them around `_start_sem` itself; they ride `extra_factory_kwargs`
  to the provider factory (`config/loader_config.py` `_acp`, where they are NAMED
  parameters -- the `**_kwargs` catch-all would swallow them silently), into
  `AcpProvider(on_gate_acquired=...)`, and from `_start_kiro_runtime_impl` into
  both `runtime.spawn` calls and the process's `create_session`. Each callback
  receives the queue's name. They are not passed to `load_session`: a
  `session/load` resume takes no gate permit.
  ONE definition each (`RunEventCoordinator._gate_exit_reset_impl`,
  `_gate_wait_mark_impl`) serves both paths, so the clock rule cannot drift
  between them; `on_gate_queued` rides the same plumbing as `on_gate_acquired`.
  Pinned by `test_subagent_startup_pressure.py` (`TestDedicatedPathGateExitReset`,
  `TestGateExitResetIsOneDefinition`) and `test_session_start_gate.py`
  (`test_gate_entry_callback_fires_before_the_wait_and_exit_after`).
- **A `session/new` timeout is congestion, never a reason for a dedicated
  process.** `AcpRequestTimeout` from the shared runtime goes to
  `_await_late_start`: the row is marked `recovering`, and the run waits for
  the `StartCollector` that still owns the outstanding request. A late answer
  the collector adopts (the attempt is still live: the run is not stopped, reaped
  or shut down, and no cancel recovery has replaced the attempt, read from
  `_cancel_retry_used`) continues the run on that session under
  `_late_start_provider` and resets the start clock again; any other verdict
  (`torn_down`, `abandoned`, `runtime_dead`) ends the attempt with a `start_abandoned:` error.
  A cancel that lands during the bind leaves the session to that attempt's own
  teardown, which keeps its record: the collector does not close it again, and the
  bind records neither its PID nor `_late_start_provider` over the respawn's. No second
  `session/new` and no `get_or_create` is issued for congestion.
- **A scope admission timeout is congestion too.** When the companion runtime's
  spawn raises `AcpScopeAdmissionTimeout` (the user systemd manager did not admit
  its scope within `_SCOPE_ADMISSION_TIMEOUT`, see
  [acp-client.md](acp-client.md#scope-admission)), `acquire_session` ends the
  attempt with a `start_timeout:` error that quotes it, the same ending an
  `initialize` timeout with no collector gets from `_await_late_start`. It
  issues no `get_or_create`, because a dedicated process would ask the same
  manager for one more scope, and it counts no L3 failure, because the runtime
  never started. An exit during the scope admission wait raises a plain
  `AcpRuntimeDead` and keeps the dead-runtime path below. Pinned by
  `test_session_sharing.py`
  (`test_scope_admission_timeout_ends_the_start_without_a_dedicated_process`).
- Only a NON-timeout failure of the shared runtime itself (dead, spawn failed)
  still falls back to the legacy per-process path (`get_or_create`); the
  explicit `reasoning_effort` / `allowed_tools` / `bare` / private memory
  constraints, and a `model` the parent's runtime cannot put one session on,
  take the dedicated path by decision, not by fallback.
- Cleanup (`_run` finally + `_force_reap`) calls `_shared_provider.shutdown()` to
  tear down only the session — it never kills the shared runtime, which other
  subagents may still use. The runtime is killed when the parent session ends
  (`SessionManager.release_subagent_runtime`).
- **A codex process takes no new subagent once one has left it.** codex starts a
  fleet of MCP server processes for each session from the operator's
  `config.toml`, and `session/close` ends the session but not that fleet
  (`acp/harness/codex.py`). So the subagent teardown marks the runtime it leaves
  (`AcpRuntime.subagent_departed`, set by `AcpSessionProvider.shutdown` before its
  first await), and `_should_use_session_sharing` answers False while the host
  `_create_shared_session` would use -- the parent's own runtime, or its companion
  -- is a codex runtime so marked. The parent's later subagents take the dedicated
  path, whose process and fleet end with the run. The fleets left on the shared
  process are bounded by the subagents that joined it before the first one left,
  and end with it when the parent session ends. kiro-cli's teardown reaps the
  session's MCP children, so a kiro process keeps taking subagents.

- **A KAS parent's own process must qualify.** Membership is necessary, not
  sufficient on KAS: `AcpProvider.is_session_sharing_eligible` asks
  `acp.kas_subagent_sharing.runtime_hosts_subagents` of the parent's own
  process: its handshake advertised `sessionCapabilities.close`
  (`AcpRuntime.can_release`), the engine recorded at its spawn
  (`bundle_engine_version`) is at or above
  `KAS_CHAT_SHARING_MIN_ENGINE`, it was not spawned in KAS machine mode nor under
  a looser `agent.sandbox` tier than a fresh start gets (`sandbox_tier_tightened`). Main
  also refuses a process the parent holds a chat-sharing lease on; this line does not
  (`providers/acp.py`, `is_session_sharing_eligible`): chats share a process by
  default here, keyed to one trust scope (`ChatRuntimeKey`), and the refusal would
  give every sub-agent of a pooled chat a process of its own. `_should_use_session_sharing_impl`
  still refuses a child there for which the engine would start MCP servers itself, to which it
  would show more tools up front, or whose web servers it has no place for
  (`fabric_session_verdict.ride_refusal`, [runtime-ownership](runtime-ownership.md)).
  Each term reads fields
  set at spawn, so the answer is safe on the event loop; anything unreadable is
  dedicated. `_run_inner` then caps a KAS parent at
  `KAS_SHARED_CHILDREN_PER_PARENT` (8) children (`_kas_shared_slot_taken`): the
  count and the reservation (`_shared_slot_reserved`) happen with no await
  between them, so racing starts cannot both take the last place; the next
  takes the dedicated path, and a dedicated fallback gives its place back. The
  bound applies only while `limits_off.PARENT_PLACES` is not lifted
  (`kas_subagent_sharing.parent_places_capped`, read by the plan and by
  `_run_inner`); it is lifted by default where chats share processes, because
  there a ninth child has no shared process to go to and would start an engine of
  its own (`test_parent_places_lift.py`). Workflow steps keep main's
  `shared_nodes` bound; a ninth step takes the dedicated path, which on this line is
  pooled and may place it on any process of the pool, the chat's own included
  ([workflows](workflows.md)). The engine dedupes user MCP servers
  across sessions by config and resolved cwd. On a process several chats share,
  each session's user servers, stdio and remote, carry a scope (`acp/kas_mcp_session_scope.py`),
  and a child placed on its parent's process takes its root chat's scope
  (`share_parent_scope`, called before its `session/new`), so in the same folder it
  joins its parent chat's servers as on main and never another chat's. Pinned by
  `test_kas_subagent_sharing.py` and `test_kas_mcp_session_scope.py`.
- **A shared child's teardown keeps a record the host would delete.** The
  non-owning branch of `AcpSessionProvider.shutdown` destroys the handle inside
  `AcpRuntime.keep_record_on_teardown` when the transcript is kept and the
  runtime `can_release()`, so `terminate_session` sends `session/close` (KAS's
  teardown verb `_kiro/session/delete` would remove what `spawn_continue`
  loads). The tombstone pruner deletes the record once no other run folder holds it back
  (`_schedule_kas_session_delete`). On kiro-cli and codex `can_release()` is
  False and the teardown is unchanged.

Backends outside `ACP_BACKENDS_SESSION_SHARING` are not eligible and use the
per-process path regardless of the flag.

### One `$KIROCREW_SCRATCH` per session tree

A parent and every process spawned on its behalf read and write ONE work
directory under one name, however the run was placed. `agent_scratch` allocates
scratch per PROCESS and the sandbox masks the whole scratch root, re-exposing
each process only its own directory (`extra_private_dirs`); on their own, that
would give a dedicated subagent process and a companion runtime an EMPTY
`$KIROCREW_SCRATCH`, so a brief the parent staged there would be unreadable to the
child, and a `_bg` runtime recycled for age or RSS mid-task would hand every
session it took over an empty directory as well.

The mechanism is one extra window plus one env value, applied at three seams:

- **What is inherited.** `work_scratch_dir`, declared on the `LLMProvider`
  ABC with a `None` default (harness-parity H14, like `tool_search_settings`)
  and answered by `AcpProvider` / `AcpSessionProvider` from the process that
  actually serves the session (`AcpRuntime.work_scratch_dir`,
  `AcpClient.work_scratch_dir`): the directory it exposes as
  `$KIROCREW_SCRATCH` — the one it inherited when it joined a tree, else its
  own allocation. `session_allocation.parent_work_scratch_dir(owner, parent_key)`
  reads the capability off the parent's live provider, never probes a client
  attribute (`None` when the parent has none); session scratch recording uses
  the same helper.
- **How a spawn takes it.** `AcpRuntime(shared_scratch=…)` and
  `AcpClient(shared_scratch=…)`, threaded through `AcpProvider` and the `_acp`
  provider factory. `AcpProvider` keeps the value itself, because on the kiro
  backend `_start_kiro_runtime_impl` REPLACES the placeholder `AcpClient` with
  an `AcpRuntime` it constructs (twice: the first spawn and the resume
  respawn), and that runtime is the process the dedicated subagent runs in.
  At spawn the path is re-validated by
  `agent_scratch.shared_scratch_window` (a plain directory directly under the
  managed root, never a link, never re-created when swept — a stale path is
  dropped and the spawn keeps its own directory alone) and marked ACTIVE for
  the sweep's grace window (its directory mtime is refreshed under
  `_SWEEP_LOCK`, the lock the sweep also takes for its final look-and-delete):
  the allocator may already be dead and the tree idle past the grace window —
  the crash-recovery case — and an hourly sweep landing between the mount and
  the adoption would otherwise delete it. The sweep's own rule (a fresh mtime is
  a live user, whoever owns it) then holds the tree for the hour a spawn needs
  seconds of; nothing is released, a second heir simply refreshes again, and the
  lock never covers marker I/O. If the refresh itself fails (`os.utime` raises)
  the window is handed out only when the sweep could not take the tree anyway —
  a live owner, or a garbled marker — and refused for a dead-owner or unowned
  tree, since mounting one without the hold is the removal-under-a-mount this
  exists to prevent; the spawn then falls back to its own directory. It is mounted as
  a SECOND
  `extra_private_dirs` window beside the process's own, and named by
  `KIROCREW_SCRATCH` (`agent_scratch.scratch_env(own, shared=…)`). `TMPDIR` /
  `TMP` / `TEMP` and `KIRO_CHAT_LOG_FILE` stay on the process's own directory:
  temp files are per-process by construction and two live processes appending
  to one kiro-cli log is the sharing the log pin exists to prevent.
- **Who passes it.** A companion runtime gets it from
  `_collect_parent_runtime_kwargs`; a dedicated subagent process from
  `subagent_manager/run_turn.py` (`_run_inner_impl`), which adds `shared_scratch` to the `get_or_create`
  kwargs (and which is also the signal that skips the warm pool —
  `pool_decision = "bypass_shared_scratch"` — because a pooled child's mounts were
  fixed when it was pre-spawned with no parent; the
  `kirocrew.session.pool.decision` counter reports it under its own `outcome`, so
  the warm hits it costs can be read against the other bypass reasons
  ([metrics](metrics.md)); a shared-session subagent needs
  nothing, it already runs in the parent's process. The `_bg` runtime's
  replacement in `session_background.get_bg_session` inherits its predecessor's
  `work_scratch_dir`, recorded on `BackgroundRuntimeState.inherited_scratch` from
  every runtime seen in the slot and from each replacement the moment it takes
  the slot (a backend switch retires a runtime without another acquisition
  reading it as a predecessor) — state rather than a call-local, because the
  stale runtime is detached and the slot cleared before the replacement spawns,
  and a replacement that fails to spawn must not leave the next call with
  nothing to hand on. The marker lives inside a directory mounted read-write
  into every agent the predecessor served, so it can be replaced with a link
  or garbage from inside the sandbox; when a replacement's spawn refuses to
  join it (`SharedScratchJoinError`, the subclass the spawners raise at their
  adopt site and nowhere else — a failure on the replacement's OWN marker is a
  plain `ScratchBoundaryError` and keeps the inherit, since that tree still
  holds the sessions' work), `get_bg_session` abandons the inherit and
  spawns with the replacement's own directory — the sessions lose their staged
  files to the tampering, the tree stays on disk unowned for a human, and the
  `_bg` slot is never locked out of a runtime.
- **With the runtime fabric on, one folder per chat inside that directory.** A
  shared engine is one process with one environment, so with one value for all its
  chats two that picked one name (`run.log`, a clone) would overwrite each other.
  `session_scratch_fabric.with_session_scratch` gives a Kiro engine session
  `chat-<digest of its key>` inside `work_scratch_dir` and sends it as
  `_meta.kiro.shellEnvironment` on `session/new` and `session/load`, which the
  engine applies to that session's shell commands and to its native sub-agents'.
  Everything else on this page stays per process: the mounted window (no new window,
  mask or refusal), `.owner`, the tree index, the sweep, `TMPDIR` and the engine
  log. So `work_scratch_dir` still names the window, a file a reply attaches is
  still looked for under it, and chats on one engine can still read each other's
  folders. A `spawn_run` child uses its parent chat's folder on either kind of
  process (`follow_parent`, called by `turn_session.acquire_session`), and so does a
  workflow step on its chat's process. The sessions of one Task Runner run (planner,
  steps, reviewer, lesson) share the run's folder, so a step reads what an earlier one
  left, and two runs stay apart; `open_task_session` calls `follow_parent` for both. A
  run process started without the run's key has no such folder, and then all its
  sessions work on the window. A session with no key (the `_bg` runtime's, the
  knowledge pool's, a sign-in mint's) stays on the window too.
  A process launched for one session gets the value in its environment
  (`launch_fabric.session_scratch`), a child of another harness included. The digest
  is of the chat's key, so a resume that is handed its recorded directory finds the
  folder again. A chat recorded on a directory it has no folder in (it worked there with
  the fabric off) keeps the directory itself, so its files stay where it left them:
  `open_folder(recorded=True)`, asked by its own process's launch or its join of one on
  that directory, puts a plain file at the
  folder's name, and every later start reads that. It also records the files at the top of
  the directory as the chat's, before another chat can join the process; they move only
  once no session is on that process, whose temporary files are there too. A session that stays on the directory is
  sent it by name too, since the process's own environment holds the folder of the chat that
  started it (the ownership check below still hands back no directory two chats'
  trees recorded). A chat placed on a process that does not mount the directory it was
  recorded in brings its files with it, before its first command (`_bring_files`): its own
  `chat-<digest>` folder is renamed into the new window, and a directory its session tree
  had alone (the fabric was off) gives its entries, less `.owner`, the engine log and the
  AWS helper's folder. So a gateway restart, which hands a shared engine's directory back to
  none of its chats, does not empty their folders. The `[SCRATCH MOVED]`
  line of such a chat (below) names its new folder and says that its files are there
  (`note_moved`). The resume says which directory it was
  (`note_earlier`, from `_recorded_tree_of_own_session_tree`); loose files in a directory
  several chats recorded go to nobody. A chat that works in the new window itself (the plain
  file at its folder's name) gets the files at the top of that window. Each entry moves by a
  rename that follows no link, into a directory made for it: the chat's folder, or, when that
  has files already, `earlier-<directory>` inside it, so no file is replaced. One durable
  record says where a chat's files are: `scratch-files.json` in the data home's `run` folder (session key
  to the directories that hold its files, `agent_scratch_trees_fabric.Place`), in a folder no
  sandbox can write and no file tool can open. It is a file of its own, so an index write,
  with the fabric off too, never drops it, and it never fills the index. It is written for
  every owner with a folder before a shared directory's bindings are retired (`note_owners`;
  while that cannot be written they stay, and the resume starts in a fresh directory),
  so the first chat to resume does not hide the others' folders, and before the first rename
  of a move, with the move as owed; when that write fails nothing moves. The entry goes only
  once every file has moved, or when the host says the directory does not exist, so a move
  that was interrupted or refused (a file held open on Windows) is finished by the chat's next
  start. Only names of directories in the scratch root are read from it. The gateway
  rewrites none of git's files: a linked worktree of a repository elsewhere keeps working, and
  git renews that repository's way back itself, but a repository that moved with its
  worktrees, or away from them, needs `git worktree repair <worktree>` run in it.
  A directory a session of the chat, a
  second start of it or a sub-agent it started may be using now (`_in_use`: the live
  processes its owner marker names) is left as it is and recorded the same way; a
  sub-agent whose process has ended holds nothing back, but on Linux a program that outlived
  its engine and still works in the folder does (`agent_scratch_users`). Before each scratch sweep
  `sweep_scratch` marks in use the directories of hibernated chats, until their idle
  timeout passes, and those a move is still owed from, for seven days; when they cannot be
  told, that pass sweeps nothing. A record that cannot be read is never taken for an empty
  one: what a chat's start wants recorded waits in the process and is laid over the file
  by the next write that lands. No entry is dropped for size. An absolute path into the old directory, written down before the move, no
  longer resolves; `$KIROCREW_SCRATCH` does. A folder that cannot be made (a link at its name, a window that
  is gone) leaves the session on the window. Limits: only the Kiro engine takes a
  value per session, so chats sharing a process of another harness still share one
  folder; and that engine does not hand the value to a command its separate process
  tool (`control_bash_process`, in the sessions that have it) starts, which sees the
  value the process was launched with. A command the shell tool puts in the
  background has the session's own value. With the fabric off nothing here runs.
- **A resumed conversation rejoins its tree.** A key whose process ended (a
  gateway restart, a transient backend exit) resumes on the tree it had, not on a
  fresh allocation whose old tree an hour's sweep would take with the work in it. The sweep keeps a tree a binding names (`agent_scratch_trees.bound_tree_names`, the persisted rows plus this process's own) past its dead owner for `_UNOWNED_IDLE_SECONDS` with no write instead of the hour, and every tree when the index cannot be read; deleting a chat whose live session the delete tears down retires that binding (`slot_teardown`), so the hour applies again. When a resume still starts in a new tree (the tree was reclaimed or refused), `get_or_create` compares the directory the key was bound to before the start (`agent_scratch_trees.previous_tree`: the binding row, else the `\x00reclaimed` row a later write moved a gone binding into, capped at 512 keys) with the provider's `work_scratch_dir`, and the next turn carries one `[SCRATCH MOVED]` line naming the new path, the old one and the rescue folder (`context_assembly.scratch_moved`). The index lives in `agent_scratch_trees`. `get_or_create` awaits
  `agent_scratch_trees.record_tree` off-loop and attempts best-effort persistence
  before publishing the session's SID. For a directory only this key owns, a failed
  write, or an index that cannot be opened, logs a warning and the session starts:
  the in-process binding to the tree this session uses is kept, so a resume in the same process rejoins it, and
  only a disk row naming another tree for the key is dropped
  (`drop_other_row`). After a gateway restart the session may get a
  fresh tree, as it did before scratch bindings were persisted. A binding the
  in-process cache refused (a stale ticket or the cap) is recorded by an owner row
  in the owner file (`agent_scratch_trees.OWNERS_FILENAME`) and then retired with
  `abandon_tree`; when that owner
  row cannot be written either, nothing records the directory, so the allocation is
  refused (`_record_scratch_tree` returns `"unrecorded"` and the start raises
  `RuntimeError`) rather than warning and starting. A binding whose earlier row for
  another tree was read and could not be dropped is retired with `abandon_tree`
  under the warn-and-start rule below: that row still names a tree on disk, so a
  restart resumes it. A start into a directory other keys own is refused the same
  way (`"unrecorded"`, `RuntimeError`) when a co-owner bound only in this process
  cannot be recorded first (`record_live_co_owners`), or when the index write fails
  and the key's owner row cannot be written either. A provider
  exposing no work tree retires the key's prior binding with
  `abandon_tree` before publishing its SID.
  Fresh no-tree starts, including pooled claims and reset successors, skip the
  retirement write when neither memory nor the persisted index has a binding
  for the key. The guard checks disk-only bindings after a gateway restart,
  including reset successors whose resume SID has already been cleared.
  Retirement screens the managed root from its existing `lstat` result, including
  Windows name-surrogate tags, instead of probing the name again.
  The retirement is read back. The in-process binding is dropped first, so a
  reset followed by a no-tree provider never resumes the discarded tree in this
  process. The old directory itself is left on disk.
  A linked or absent managed root makes retirement a successful no-op: no index
  is read or written through it. An unreadable real root is not treated as absent.
  Registration, no-tree retirement and failed-join retirement drain their executor
  work under the existing allocation registry lock before propagating cancellation,
  including repeated cancellation. A replacement waits until the old write has
  finished: a late retirement cannot remove its binding, and a late registration
  cannot restore a binding it retires. A failed-join retirement retires only the
  binding that still names the tree that failed to join
  (`abandon_tree(key, only=...)`), so a successor another allocation already
  bound for the key is kept. Retirement issues no registration ticket
  and does not advance the ticket floor beyond the binding it removes.
  Shutdown and end-of-session fences are
  checked again after the write attempt. If retirement cannot be persisted, allocation
  logs a warning naming the resolved index path and the session starts, as a resume
  did before the index existed (except the cache-refused case above, whose owner row
  must land); after a gateway restart the key may rejoin its own earlier
  tree, never another key's. A resume
  (`resume_sid` set, persistent memory only) reads the binding with `agent_scratch_trees.recorded_tree` and
  passes it as `shared_scratch` only after an ownership check
  (`session_allocation_parts.scratch_ownership._recorded_tree_of_own_session_tree`); the
  in-process cache is optional for restart durability. The check places every key bound to
  the directory, plus any key in its quarantine mark, in a session tree: a dashboard chat by
  its live slot, a subagent by the `parent_session` of its run record. A chat with no live slot
  counts as its own tree. The gateway reader also says whether each placement is verified
  (`crew_mode.share_tree_placement`): not when a hop came from a metadata line's own unchecked
  claim or when the root is not a live slot, which covers the unverified-creator sentinel and a
  `cron:` creator. An unverified chat counts as its own tree. A key that cannot be placed (a cron job, a channel thread, a subagent
  whose run record was pruned) also counts as its own, unverified tree: a co-owner is never
  dropped from the comparison. A dedicated subagent's binding also records the
  parent session the gateway spawned it for (in the owner file's `parents` section when
  the index could not take the binding); once its run record is pruned, that parent counts
  only when it resolves, verified, to the same root as another current owner. A subagent with
  neither a run record nor a parent row (bound before parent rows were written) is placed the
  same way by the session its durable task row was accepted under
  (`taskq.recorded_sessions.recorded_session_key`, a `subagent` row only); the tombstone prune copies a
  record's `parent_session` into the parent row before it cleans any of the run's sessions. When that copy fails for a key a persisted binding names, the prune keeps
  the folder, with every session it records, and warns once, for at most `_UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS` (90 days) after the
  run died; past that it removes the folder and logs the run at warning. A subagent
  none of the three places still counts as its own identity, and the quarantine's warning names
  the directory, the keys, and whether the task store was open or had no row. A subagent whose
  parent chain (run records, or parent rows where a record is pruned) runs through owners of
  the same directory to a channel or cron owner takes that owner's identity and flag. Owners that
  resolve to one tree rejoin. When they disagree, the check loads the persisted lineage (crew
  log on and its session-tree projection seeded and settled) and places them again. Two or more
  trees under a settled lineage, with every owner verified, retire every binding to the directory and mark it, in one index write, with every owner known when the index lock is taken (held refusals included)
  (`agent_scratch_trees.abandon_tree_all`; too large to write, nothing is retired on disk, so
  every owner stays bound and the next check refuses it again), and the resume starts in a fresh directory. `parent_work_scratch_dir`
  never hands a marked directory to a new spawn, and a respawn never remounts one (`acp/launch.py`).
  Each of those mounts also runs the ownership check for a directory with two or more binding
  owners, row or no row (`agent_scratch_trees.resolve_open_ownership`), and mounts it only when
  they resolve to one tree. The check before a spawn admits the directory in the same
  index-lock acquisition as its refusal read (`agent_scratch_trees.admit_mount`), and the
  admission stays pending until the spawn is recorded: once the check after the spawn has
  passed, or on Windows right before the suspended child is resumed
  (`acp/launch_child_stop.admitted_until_resume`). A refusal written while it is pending
  (`quarantine_tree`, `abandon_tree_all`, a held refusal) revokes it, and the child is
  stopped and the spawn fails transiently, as when the check after the spawn sees the
  refusal. A session-tree adoption or release writes no scratch row, so it flags every
  pending admission instead (`lineage_moved`), and the check after the spawn weighs the
  owners again before it ends the admission (a lineage still moving after two rechecks
  stops the child and fails the spawn transiently, leaving the directory for the next spawn
  to check; on Windows a move before the resume does the same). A mark that lands after the admission
  ends finds a running child, which no refusal stops. An
  unavailable lineage quarantines the directory instead: nothing is retired, and the
  resume starts in a fresh directory. While a directory carries a mark, any marked owner whose
  tree cannot be resolved also refuses it, and the mark clears only when every marked owner
  resolves to the one tree. Retirement and the mark it may need run as one shielded unit, so
  a cancelled resume cannot leave one without the other.
  A fresh conversation on a reused key, including a provider switch, starts its own tree. The
  index is `.trees.json` in the managed root, not `session_map.json`: the root is
  masked from every sandboxed process, while the session map is agent-writable,
  and a tree name an agent could rewrite would let it mount another session's
  directory on its next resume. The sweep removes directories only, so it never
  touches the index, rows whose tree is gone are dropped on each write, and an
  update exceeding the 1 MiB read limit leaves the existing index untouched.
  Live bindings, registration tickets and persistence guards share admission capped at 4096 keys,
  with keys at most 1024 characters, directory names at most 255, and retained
  full paths at most 32768. A cached path from a different data home is retired,
  never remapped by basename under the current root.
  Admission retires reclaimed bindings and their tickets. A scalar retired-ticket
  floor refuses delayed writers for unretained keys; retained keys keep their
  own ticket ordering, including after a failed persistence attempt. A verified
  matching disk row clears the persistence guard, so retiring a successfully
  persisted binding preserves other disk-only resumes. Retiring an unresolved
  guard or refusing admission captures one disk snapshot, bounded by the same
  1 MiB read limit, with one warning on that transition. The snapshot excludes
  all live bindings and the affected key; subsequent admissions and refusals
  remove only their own key. It only shrinks, so rejected keys cannot grow an
  unbounded tombstone set. Unrelated disk-only resumes keep their trees, while
  an affected key starts fresh rather than resurrect a persisted predecessor.
  The snapshot is bound to its original root and never refreshed until gateway
  restart; a failed snapshot read leaves no disk fallback and logs a warning.
  Retained bindings still resume normally, and a newer registration can use capacity freed by
  reclamation. A failed binding write or full admission cap logs a warning and
  skips persistence without refusing session starts; an in-memory binding alone
  does not establish restart durability.
  The artifact store refuses the index on both its read and its write side.
- **Every process seam is enumerated.** A seam that starts a kiro-cli process
  and forgets `shared_scratch` reproduces the bug with no red test, so
  `test_subagent_shared_scratch.py::TestEveryProcessSpawnSeamIsAccountedFor`
  scans `src/` for every `AcpRuntime(` / `AcpClient(` construction: each passes
  `shared_scratch=` (or a caller-filled `**kwargs`) or is listed as a standalone
  process with the reason it has no session tree to join (the review-sage
  worker pool, the knowledge LLM pool). A new construction site fails the test
  until it is placed.

Ownership names every user. Each process that mounts a tree it did not allocate
ADDS itself to the tree's `.owner` marker once live (`agent_scratch.adopt_owner`;
one pid per line, read-modify-write under a process-wide lock, dead pids pruned
on the way, and `sweep_dead_scratch` keeps a directory while ANY named pgroup
lives, asked before it walks the tree and again after the walk).
Naming only one side is wrong whichever process dies first: a parent
that crashes under running dedicated children, or a successor that fails beside
its draining predecessor, would leave a dead-only marker over a live user and
the sweep reads dead-plus-idle as reclaimable. Outcomes: `"refused"` (a link
where the marker belongs) reaps the spawn exactly as the own-directory marker
does; `"stale"` (the append failed AND the old marker could not be cleared) reaps
too, since that is precisely the deletion-under-a-live-process state;
`"unwritable"` leaves the tree UNOWNED — never deleted in place, and moved into
the quarantine only after a week with no write in it (`_UNOWNED_IDLE_SECONDS`;
never under a `KIROCREW_SCRATCH_ROOT` override, which can hold the operator's
own folders), a move a human can undo rather than a loss — and warns. Only Linux can tell that
a live process still uses such a tree (`agent_scratch_users`, which then keeps
it); on macOS and Windows the week with no write is the only hold. `"garbled"` (a marker
this module did not write: not integers, oversized, not a regular file) also
only warns and proceeds: the sweep skips such a tree for good, so mounting it
risks a leak and never a deletion, and a fatal answer would let any agent
process the tree is mounted into veto every later spawn on it by scribbling over
the marker. The marker is read to
EOF under the size cap, never in one `read`: a short read hands back a prefix,
and a prefix naming only dead pids reads as a dead owner over the live pid the
tail names. It is opened `O_NONBLOCK`: a FIFO planted at the marker's name
passes the link check and `O_NOFOLLOW`, and a blocking open with no writer
would park the sweep or a spawn's adopt forever; non-blocking, the open returns
and the `fstat` regular-file check rejects it.

A dead, idle tree that holds a git repository keeps only its work, in `<data home>/rescue`, which no sandbox tier masks (`agent_scratch_rescue`). Before the final look under `_SWEEP_LOCK`, `agent_scratch._plan_rescue` lists the repositories by the walk `holds_git_repository` uses (`_repositories`) and `agent_scratch_rescue.save_work` runs git on each into a random `.saving-*` staging entry: a `git bundle` of `--all --not --remotes` for an independent repository (for a linked worktree, only a detached `HEAD` no branch, tag or remote-tracking ref reaches), and two `git diff --binary` patches over a copy of the index: `--cached` against `HEAD`, and the work tree against that index with the untracked text files added intent-to-add (any object `add` writes goes to a throwaway object store); `--ignore-submodules=dirty` keeps gitlink changes. A write anywhere in the tree while git ran discards the save for this sweep. A tree with nothing to save is deleted outright. Under the lock `agent_scratch_rescue.finish` publishes the entry as `<UTC time>-<name>` first, then runs `git worktree remove --force --force` in the repository of each linked worktree whose repository is outside the tree, then deletes the tree; a spawn that touched the tree since the idle reading discards the staging entry. Git on agent-written repositories runs only through `sandboxed_spawn_argv` (strict, `extra_private_dirs` naming the tree, `popen_limited`/`run_limited`); with no sandbox backend (Windows, a Linux without user namespaces) the save fails and the tree takes the whole-tree quarantine. Every call also carries `core.hooksPath=/dev/null`, `core.fsmonitor=false`, `protocol.allow=never`, `--no-pager`, `--no-replace-objects`, `--literal-pathspecs`, an empty value for every `filter.<name>.*`, `diff.<name>.*`, `merge.<name>.driver` and `hook.<name>.command` the repository's resolved config lists, and an environment with no `GIT_*` value of the gateway's plus `GIT_CONFIG_NOSYSTEM=1` and `GIT_CONFIG_GLOBAL` at the null device; each call is killed at `GIT_TIMEOUT_SECONDS` or past its output limit. The git directory and every pointer file (`.git`, `commondir`, the worktree's `gitdir`) are read by hand with `lstat`; a git directory outside the tree, `objects/info/alternates`, a `.git` link, a link (or a path leading outside the tree) at any of `_GIT_DIR_PARTS`, a linked worktree its repository does not record at this path, more than one stash, an unreadable untracked file, unmerged index entries, assume-unchanged or skip-worktree entries, local `lfs/objects`, a `.git/modules` repository no checkout uses, a registered worktree outside the tree, or a bare repository holding worktrees raises `RescueFailed`; so does an `OSError` (`_plan_rescue` turns one into it), and so does any git failure, a timeout, or work larger than the cap: the tree then takes the whole-tree quarantine below and its name joins `_UNSAVEABLE`. `enforce_limits` deletes entries `RESCUE_TTL_SECONDS` after their time and the oldest first while the folder is over `agent.scratch_rescue_cap_gb`. Each sweep converts a quarantined tree that holds a repository and had no write for the grace window the same way (`_convert_quarantined`, reading git's recorded paths against `scratch/<original name>` and running `git worktree repair` before the remove), and removes `.quarantine` once empty. An ownerless tree with no repository is still moved whole.

The rescue folder is shared: every sandbox tier can read, change and delete the saved work of every session in it, by the owner's choice (#59086), so a saved entry is the operator's copy of a dead tree's work, not a private one.

A quarantined tree keeps the work, not what tools rebuild: the sweep strips
its regenerable subtrees (`agent_scratch._strip_regenerable`). Those are the
names in `_REGENERABLE_DIRNAMES`, venvs, top-level pytest basetemps, native
build output (`agent_scratch_build_output`) and tool caches
(`agent_scratch_tool_caches`: npm's `_cacache` holding `content-v2` or
`index-v5`, `node-compile-cache`, and a directory whose `CACHEDIR.TAG` starts
with the convention's signature). The tag is the only file read, without
following a link and only the signature's bytes. The sweep does not walk a
young tree again on every pass (`agent_scratch._strip_unless_unchanged`): it
walks one in full at least once per `_STRIP_RECHECK_SECONDS` (24 hours), and
also on the first sweep after its top folder changes (an entry added, removed
or renamed there, or its times set), after a walk that removed something or
could not list a folder or read or remove an entry, after a walk that began within
`_STRIP_MARK_SETTLE_SECONDS` (2 seconds) of a change to its top folder, and
after a gateway start, since the mark of a complete walk (its top folder's
device, inode, mtime and ctime, read before the walk) is kept only in memory.
A change below the top folder moves none of the times the mark holds, so it
waits for the next full walk. Nothing works in the quarantine, so a
re-walk of an unchanged tree removes nothing, and it was most of the sweep's
`lstat` cost. Marks of trees that left the quarantine are dropped each pass.
Each move into the quarantine
and each expiry delete logs a WARNING, the gateway's default level, because
the line is the user's only notice of the delete date.

The sweep keeps what a walk found, in memory only (`agent_scratch_sweep_memo`),
and a memo hit only ever keeps a tree: no tree is deleted or moved into the
quarantine without a full walk in the same wake. A dead-owner tree whose last
walk found a newest write younger than the hold this wake works out for it (the
grace, `_UNOWNED_IDLE_SECONDS` for a tree a binding names, or
`_HIDDEN_USER_IDLE_SECONDS` while the process that could not be inspected, for which
an earlier wake kept it, still cannot be), and whose top folder's device, inode,
mtime and ctime are unchanged, is kept with no walk,
provided that newest write is not ahead of this wake's clock. A clock set back
behind that write walks the tree again. The memo stores that newest write,
never a deadline, and the hold is read again each wake, so a deleted chat's
tree gets the grace back at once. A write only moves a tree's newest time
forward; a change that moves it back (a file overwritten with an old mtime,
coarse mtimes) can delay a reclaim by at most one hold. A delete the filesystem
refuses, of a dead owner's tree in the root or of an expired quarantined tree,
is not tried again while no write in the tree is newer than the retry's key,
until `_REFUSED_RETRY_SECONDS` (24 hours) of sweep time have passed. The key is
the clock read after the refusal (in the root, after the owner marker goes
back) plus `_STAMP_SLACK_SECONDS` (2 s, for a filesystem that stamps a write
past the clock: FAT rounds up to 2 s, and CPython 3.12 on Windows reads a
15.6 ms tick), so recording a refusal needs no walk. The tree's hold still
counts from its newest write (in the root, that marker), so a tree a binding
names waits its week, as it does with no memo. A write in the tree ends the
wait, and the tree is tried at the first wake past its hold. A `chmod`, a
released file lock, a write that keeps an old mtime (`cp -p`, `tar -x`,
`rsync -t`) and a write within the slack of the key move no time past the key,
so such a tree waits the day. The sweep's `will retry` line about a refused
delete of a tree is a WARNING at most once a day and DEBUG between; in the
root, the counted `rmtree_force` line comes only with that WARNING. A
one-tree sweep (a Codex kill) reads and writes neither memo, so
a delete it could not finish is left to the hourly sweep, past the hold.
Pinned by `test/scale_budget/test_scratch_sweep_budget.py`.

A user the marker cannot name keeps the tree too. A process that left every
named group, such as a tool that daemonized out of a runtime (fork, `setsid`,
fork) and outlived it, is out of reach of the group probe, and of the kill path
once it is reparented. A runtime swap leaves one holding the dead runtime's OWN
directory as its `TMPDIR`, because the successor adopts only the tree's first
directory. So before the sweep reclaims a tree whose named groups are all dead,
it reads the process table once per pass (`agent_scratch_users.scratch_users`,
Linux `/proc`) and keeps any tree that a live process still uses: a
`SCRATCH_ENV_KEYS` value in its exec-time environment, its working directory or
an open descriptor names a path inside it. The first pass that keeps such a tree
for a pid logs a WARNING naming the tree and the pid, and so does the first pass
`_KEPT_REWARN_SECONDS` (24 hours) after that WARNING, so the line comes back
about once a day while the tree is held; the passes between log it at
DEBUG (`agent_scratch._log_kept`). A different pid on the tree warns at once,
and so does the same pid with another start id (`platform_compat.get_process_start_id`),
since that is a recycled pid.
The memo (`_KEPT_WARNED`, in memory only, one entry per tree) drops a tree when
a pass finds no live user of it, and at the end of each full pass once the tree
is gone or its pid has exited. The first pass after that process is gone
reclaims the tree. The exec-time environment of the sweeping process and of each exec
supervisor above it (`platform_compat.is_exec_supervisor_of_this_process`, such
as the `toolbox-exec` launcher that runs the gateway as its child) is not read:
a gateway started from an agent shell keeps that shell's exports there after it
dropped them (`drop_own_inherited_scratch_env`), a `kirocrew server restart`
run from an agent shell starts the launcher with them, and reading them would
keep that shell's tree for the gateway's whole life. Their working directories
and descriptors still count. On macOS and Windows nothing here lists every
process's environment, so the named groups stay the only liveness signal there.
Pinned by `test/test_agent_scratch_live_users.py`.

A process that is not dumpable (`prctl(PR_SET_DUMPABLE, 0)`, file capabilities, a
setuid program) refuses all three reads, so nothing says which tree it uses.
While such a process of this user is alive, a dead tree it can have been started
in (`agent_scratch_hidden.possible_user`) stays in place until three weeks with no
write in it (`_HIDDEN_USER_IDLE_SECONDS`, the time a tree with no owner record
spends in the root and the quarantine together). Until then the sweep logs
"cannot be inspected and may still use it" on the same once-a-day rule. Hosts run
many such processes, so three rules say which of them count:

| Rule | What it leaves out |
|---|---|
| The process is an orphan (`is_orphan`): its parent, past hidden parents of this user, is gone or adopts orphans: pid 1, this user's `systemd`, the init of another pid namespace, or a process above the gateway that is in another session than its child | `sshd-session` of an SSH login, `sudo` in a shell, and the servers a live agent or the gateway started |
| It started after the tree was created | `ssh-agent` from login |
| The tree's owner record was written since pid 1 started | After a reboot, every older tree |

A gateway that is itself pid 1 cannot tell a server it started from an orphan it
adopted, so both count there. For a stepped clock the second rule allows a day (`_CLOCK_SLACK_SECONDS`) and the
third an hour (`_BOOT_SLACK_SECONDS`), from the earliest boot time read
since the gateway's first sweep: a paused virtual machine reads a later one. A date that cannot be read rules nothing out. A process whose main thread ended before
its others is read the same way. A `/proc` mounted with `hidepid=2` or
`hidepid=ptraceable` does not list such a process at all. Where the mount does that to
this user's own processes (`agent_scratch_hidden.leaves_ours_out`, the kernel's rule:
not for a holder of `CAP_SYS_PTRACE`, as root normally is, nor, with `hidepid=2`, for a
member of the mount's `gid=` group; inside a user namespace neither is proof), or
where `/proc` cannot be listed, one may exist unseen, so each dead tree
waits the three weeks, and the log line names no pid. `subset=pid`
leaves no process out. A tree with no owner record keeps its own rule. A Codex kill (`only=`)
has just confirmed that its process tree ended and skips this rule. Pinned by
`test/test_agent_scratch_unreadable_users.py`.

A ROOT that respawns is still its tree. An `AcpClient` whose process exited and
is respawned by `ensure_ready`, an `AcpRuntime` respawned on the same object,
and an `AcpProvider` restarting the kiro runtime that served a session all
promote the directory the previous process exposed to `shared_scratch` and join
it like any inherited tree (validated, dropped if swept, adopted once live) —
the children spawned before the restart mounted that directory, and the work
staged in it is what the session was doing. `AcpProvider` records the tree off
the LIVE runtime once it takes over (`runtime.work_scratch_dir`), not the value
it was constructed with: an inherited window that was swept is dropped by the
spawn, and a restart that re-sent the swept path would drop it again and start a
third tree, losing what the first runtime staged.

Lifetime, stated on purpose: the `_bg` runtime's tree chains across every
recycle, so it lives as long as the gateway (and any agent process that outlives
it) rather than rotating with each recycle. Only the
work products under `$KIROCREW_SCRATCH` chain; `TMPDIR` temp files and the
kiro-cli log stay on each process's own directory and still rotate per recycle,
and `cap_kiro_cli_logs` still bounds the logs. Work products are what a session
deliberately keeps for its own duration, so their lifetime is the session
tree's — the accepted trade for a directory that never vanishes under a live
session. For the `_bg` runtime specifically that tree is the gateway's: every
dashboard session's work products accumulate in one directory under
`<data home>/scratch/` for as long as the gateway (or any agent process that
outlives it) runs, and nothing in-tree prunes or size-caps it — a bound would
delete a live session's files, which is the defect this mechanism removes. The
operator monitors disk for it as for the rest of the data home
(`src/kiro_crew/docs/troubleshooting.md` names the path and the remedy); the
directory is reclaimed by the ordinary liveness sweep once the gateway and its
runtimes are gone, and a gateway restart starts a fresh one. Siblings from OTHER trees stay masked either way: the mask is a
per-tree boundary, and this widens the window to the tree, never lifts the
mask. Pinned by `test/test_subagent_shared_scratch.py`.

Host runs of the shared window, with what each one did and did not show (the
check: stage a file under the parent's `$KIROCREW_SCRATCH`, spawn a dedicated
sub-agent, read the file back from it):

| Host | What the run showed | Not verified |
|---|---|---|
| Linux, namespace sandbox | The shared window is mounted and the sub-agent reads the parent's staged file. | — |
| macOS 26.7.1, arm64 | The sub-agent got the same `$KIROCREW_SCRATCH` path, read the parent's staged file, and wrote a new file there. | Which sandbox layer the sub-agent ran in. The helper ran under kiro-cli's agent server and no Kiro Crew sandbox was seen above it, which fits the delegated path leaving private windows out. The Seatbelt profile carve-out is pinned at profile-text level by tests only; no `sandbox-exec` run has shown it. |
| Windows | The sub-agent got the same `$KIROCREW_SCRATCH` value and read a staged marker back by that path. | The sandbox layer the spawn got (not surfaced in the run's output). Isolation differs on Windows. |

So on all three hosts a dedicated sub-agent reached the parent's staged file.
Only on Linux is the sandbox layer known. On macOS and Windows the runs do not
show the sub-agent was sandboxed at all, so they say the path works, not that
it works inside a Kiro Crew sandbox.

### Parent end ends the children, on every backend

Reaping the companion runtime ends the children of a harness that multiplexes
them onto one process, because killing that process is what ends them — a side
effect, not a decision. A harness running one process per child has no entry in
`_subagent_runtimes`, so the reap reaches nothing and its children outlive the
conversation that asked for them, each holding an agent process and that process's
MCP fleet until the run ends. Backends outside
the positively named sharing set take that path; the set currently contains
`kiro` and `codex`.

So every lifecycle site that releases a companion runtime also ends the parent's
runs, through the two halves above. The boundary is not re-derived per surface:
because it rides the release, the dashboard, a channel command and the idle sweep
all inherit it without a call of their own, and no backend is named anywhere in
it. `session.md` lists the sites and the two exemptions.

### `task_kind` (spawn_run, `POST /api/spawn`)

`task_kind` (`coding` / `research` / `writing` / `review`, optional, batch-wide,
overridable per `tasks[]` object) names what the work is. It selects the role
`subagent_<kind>` in the owner's `agent.role_models` / `agent.role_efforts`; it
never names a model or level, and unpinned it changes nothing. For each field the
kind's role pin outranks the plain `subagent` pin and the `subagent_light` pin, and
from there it is a pin like any other: the sharing plan places it and hands it to
the provider factory as the spawn's model and effort. The worker's start backend is
resolved from its admitted execution off-loop before a kind's model is judged; the
admission pricing probe keeps the plain role model when it has no resolved backend.
Order and safety:
[model-selection](../common/model-selection.md#per-task-kind-roles-agentrole_modelssubagent_kind).
It is carried through the stagger queue (`queue_params`) and on `SubagentInfo`; a
continuation inherits it, including after a gateway restart and when the caller
names a model, so the kind's role effort can still resolve for that model.
A dashboard retry of a failed run (`POST /api/spawn/{agent_id}/retry`) starts as
the failed run's kind on both of its branches: the fresh spawn passes
`task_kind` from the record, and a retried follow-up takes it through the
continuation (`_settings_from`).
A nonempty kind is persisted beside the run's model provenance in `state.json`;
a recorded value outside the closed kind vocabulary is ignored. The kind's role
model is recorded as `requested_model`, so a different served model produces the
same downgrade warning as a per-call or plain role pin.
