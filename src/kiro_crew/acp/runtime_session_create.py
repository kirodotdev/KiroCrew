"""``session/new`` end to end.

``create_session``, the hand-off of a start that outlives its budget to its collector and
the teardown of a late session, the finish every answered start shares, and the
entitlement probe session that is never prompted.

Each function here whose first parameter is ``self`` is an ``AcpRuntime`` method: the class
binds it by name, so it reads and writes the runtime's own state on the instance, and a patch
of the method on the class or on an instance reaches every caller.

Instance fields written: ``_entitlement_probe_attempt_at``, ``_entitlement_probe_result``,
``_entitlement_probe_result_at``, ``_first_session_ready``,
``_saw_delegate_launch_failure``, ``_saw_kas_engine_refusal``,
``_saw_sandbox_init_failure``, ``_session_cwds``, ``_session_harness_states``,
``_session_inits_in_flight``, ``_session_queues``, ``_start_collectors``, ``_stderr_lines``,
``recording_allowed``.

Instance fields read: ``_acp_backend``, ``_agent``, ``_agent_capabilities``, ``_agent_version``,
``_crew_agent``, ``_dead``, ``_entitlement_probe_lock``, ``_expect_mcp_reports``,
``_fold_mcp_frame``, ``_hold_project_servers``, ``_host_sends_mcp_init``, ``_initialized``,
``_kas_telemetry_sent``, ``_learn_unprojected_agent``,
``_mcp_gateway_overlay``, ``_member_context``, ``_model``, ``_open_mcp_report``,
``_pending_init_notifications``,
``_pid``, ``_pool_lookup``, ``_process``, ``_record_tree_in_background``,
``_refuse_over_ceiling_start``, ``_remote_session_servers``, ``_remote_workspace_agents``,
``_sandbox_wrapped_by_crew``, ``_session_label_elements``, ``_start_collect_timeout``,
``_start_time``, ``_wire_mode_id``, ``_work_dir``, ``_workflow_sink``, ``_write_remote_token``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from copy import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping

from kiro_crew import kas_registry_loopback, session_head, turn_timing
from kiro_crew.acp import (
    kas_approve_for_me,
    kas_cli_settings,
    kas_client_secret,
    kas_env_launch,
    runtime_start,
)
from kiro_crew.acp._dispatch import (
    attach_kas_custom_agents,
    build_session_new_params,
    parse_session_modes,
)
from kiro_crew.acp.kas_agents import hoist_servers_for_session
from kiro_crew.acp.kas_agents_session_hoist import waited_start_secs
from kiro_crew.acp.kas_client_secret import client_credentials_names
from kiro_crew.acp.kas_settings_mcp import without_excluded_stubs
from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint
from kiro_crew.acp.mcp_prune import PruneResult, prune_session_servers, record_pruned
from kiro_crew.acp.mcp_reattempt import retried_over_loopback
from kiro_crew.acp.mcp_startable import PrunedServer
from kiro_crew.acp.member_goal_mount import mount_member_goal_tools
from kiro_crew.acp.runtime_models import _substitute_model_from_advisory
from kiro_crew.acp.runtime_session_setup import (
    _disable_check_scope,
    _drop_withdrawn_stubs,
    _kas_worker_stub_names,
    _pooled_session_servers_and_ref_spec,
    _with_runtime_ipc_pickups,
    registry_record_waits,
)
from kiro_crew.acp.runtime_start import _START_COLLECT_TIMEOUT_DEFAULT, StartCollector, StartPermit
from kiro_crew.acp.session_frame_queue import set_parked
from kiro_crew.acp.session_handle import (
    AcpFrameTooLarge,
    AcpRequestTimeout,
    AcpRuntimeDead,
    AcpRuntimeError,
    AcpSessionHandle,
    _load_watchdog_settings,
    advertised_models_from_session,
)
from kiro_crew.acp.session_handle_agent_turns import new_session_queue
from kiro_crew.acp.session_handle_model_selection import START_WAIT_END
from kiro_crew.acp.session_handle_runtime_contract import host_refused
from kiro_crew.acp.session_mcp import session_mcp_server_is_disabled
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_APPROVE_FOR_ME,
    ACP_BACKENDS_MCP_WIRE_REINJECT,
    ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP,
    ACP_BACKENDS_SEED_LOCAL_SETTINGS,
    METHOD_SESSION_NEW,
    JsonRpcMessage,
)
from kiro_crew.agent_files import kas_wire_agent_id
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS
from kiro_crew.agent_sdk.tool_search import with_client_meta_settings
from kiro_crew.bot_chat_ending_fence import (
    abandoned_start,
    capture_start_snapshot,
    current_start_key,
    runtime_session_start,
)
from kiro_crew.config import live
from kiro_crew.dashboard.side_readonly_spec import kas_offered, unavailable_mode_explanation
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kas_workflows.chat import is_chat_session_key as kas_is_chat_session_key
from kiro_crew.kas_workflows.chat import wants_workflows as kas_chat_wants_workflows
from kiro_crew.kas_workflows.chat import with_workflow_tools as kas_with_workflow_tools
from kiro_crew.kas_workflows.chat import workflow_settings as kas_workflow_settings
from kiro_crew.mcp_gateway.session_servers import attach_stub_start_priority
from kiro_crew.providers.mirrors.registry import has_mirror
from kiro_crew.start_priority import START_QUEUE_SESSION_NEW, StartPriority, notify_start_queue

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

#: The runtime's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.runtime")


class AcpSessionStartTimeout(AcpRequestTimeout):
    """``session/new`` exceeded its budget while a :class:`StartCollector` still owns it.

    Distinct from a bare :class:`AcpRequestTimeout` so a caller can tell "the
    answer was lost" from "the request never went out": the session may still
    be created by the runtime, the collector holds the request id, and the
    caller may :meth:`StartCollector.adopt` the late session or let the
    collector tear it down. Re-queuing the task, or starting a dedicated
    process in its place, would leave that session running unowned.
    ``collector`` is None when the request never reached the wire (nothing to
    own). ``start_sample`` is the adaptive controller's id for this start's
    timed-out sample (0 when none was recorded): the run that owned the start
    keeps it, so its failure while starting counts once with the start.
    """

    def __init__(
        self, message: str, *, collector: "StartCollector | None", start_sample: int = 0
    ) -> None:
        super().__init__(message)
        self.collector = collector
        self.start_sample = start_sample
        # Every instance of this type is by definition a session start that did
        # not answer in time; see AcpRequestTimeout.session_start_failed.
        self.session_start_failed = True


# Named by the path callers import them from: an error chain renders each raised class
# as ``module.qualname`` (``kiro_crew.subagent._describe_exception``), and that text
# reaches the Subagents panel and tracebacks, so this module's name must not leak into it.
AcpSessionStartTimeout.__module__ = "kiro_crew.acp.runtime"


# Entitlement probe (probe_advertised_models). The probe session carries only
# project-server refusal stubs and activates no mode, so it is cheaper than a chat;
# the timeout is still generous because the probe runs exactly when something is
# already wrong (a rejection is being revalidated) and a loaded host must not
# turn a recoverable verdict into a spurious probe failure.
_ENTITLEMENT_PROBE_TIMEOUT = 30.0
# A fresh answer is reused for this window so a burst of rejections (several
# chats revalidating at once) costs one round-trip, not one per rejection.
_ENTITLEMENT_PROBE_TTL_SECS = 20.0
#: The most times one start re-sends ``session/new`` after a model-substitution
#: refusal: once naming a served pin, once more naming the model the backend offers.
_SUBSTITUTION_RESENDS = 2

#: Closes of ``session/new`` requests their caller abandoned (asyncio keeps only
#: weak task references).
_ABANDONED_NEW_CLOSES: set[asyncio.Task[Any]] = set()


def _add_start_phase(phases: dict[str, float] | None, name: str, started: float) -> None:
    """Add the time since *started* (``time.monotonic``) to ``phases[name]``, in ms.

    *phases* is the provider start's map, one ``kirocrew.session.startup.duration``
    point per entry; ``None`` times nothing.
    """
    if phases is not None:
        phases[name] = phases.get(name, 0.0) + (time.monotonic() - started) * 1000.0


def _log_mcp_settle_times(runtime: AcpRuntime, session_id: str, sent_at: float) -> None:
    """Log, once the session is ready, how long its MCP servers took to report.

    One INFO line, when a server reported or a declared one has not yet: the time
    from the ``session/new`` request (*sent_at*, ``time.monotonic``) to the ready
    session, how many servers reported, how many declared ones are still starting
    (they report after this line), and the five slowest, each to the frame that
    first reported it up or failed (``McpSessionReport.settled_at``). Like the
    start's other structured lines it names no session.
    """
    report = runtime._mcp_reports().get(session_id)
    if report is None:
        return
    starting = report.still_starting(report.declared)
    if not report.settled_at and not starting:
        return
    slowest = sorted(report.settled_at.items(), key=lambda item: item[1], reverse=True)[:5]
    logger.info(
        "acp_session_mcp_init ready_ms=%.0f servers=%d starting=%d slowest=%s",
        (time.monotonic() - sent_at) * 1000.0,
        len(report.settled_at),
        len(starting),
        ",".join(f"{name}:{(at - sent_at) * 1000.0:.0f}" for name, at in slowest),
    )


async def _kept_to_its_end(
    runtime: AcpRuntime, request: Awaitable[dict[str, Any]], harness_state: Any
) -> dict[str, Any]:
    """Await *request*, a ``session/new``; for a Bot chat's start or on a per-session
    host, keep it to its end.

    A start cancelled while the adapter works on it would otherwise leave a session
    resident with no owner on a process other chats keep alive: the request is
    shielded, and the session it answers with is closed once it arrives
    (``terminate_session``), unless one of that id is registered by then. A Bot
    chat's start stays held, and that session on the chat's record, until the
    close is confirmed (``abandoned_start``). A timeout the caller is still there
    for keeps the late-start collector's handling; one raised after the caller
    left is closed as above when its late answer lands.
    """
    if harness_state is None and not current_start_key():
        return await request
    pending = asyncio.ensure_future(request)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        finish = abandoned_start(runtime, f"new:{id(pending)}")
        pending.add_done_callback(lambda done: _close_abandoned_new(runtime, done, finish))
        raise


def _close_abandoned_new(
    runtime: AcpRuntime, request: asyncio.Future[Any], finish: Callable[..., None] = lambda *_: None
) -> None:
    """Close the session an abandoned ``session/new`` created, once it answered.

    A request that timed out after its caller left hands its late answer on
    (``adopted_future``, as ``_send_and_await`` builds it for the start collector):
    that answer is closed the same way when it lands. *finish* settles the chat's
    start by this request's own outcome (``abandoned_start``): a refusal the host
    answered left no session; no answer, or a close not confirmed, stays kept.
    """
    if request.cancelled():
        finish()
        return
    error = request.exception()
    if error is not None:
        adopted = getattr(error, "adopted_future", None)
        if isinstance(adopted, asyncio.Future):
            adopted.add_done_callback(lambda done: _close_abandoned_new(runtime, done, finish))
        else:
            finish("", host_refused(error))  # only the host's own refusal created nothing
        return
    answer = request.result()
    session_id = str(answer.get("sessionId") or "") if isinstance(answer, dict) else ""
    if not session_id:
        finish("", True)
        return
    if session_id in runtime._session_queues:
        finish()  # an id someone holds now: no close of it here, so it stays kept
        return
    task = asyncio.ensure_future(runtime.terminate_session(session_id))
    _ABANDONED_NEW_CLOSES.add(task)
    task.add_done_callback(_ABANDONED_NEW_CLOSES.discard)
    task.add_done_callback(lambda _t: finish(session_id))


def revoked_on_failed_start(start: Any) -> Any:
    """*start* as it is, or with the switch on inside the fabric's grant revoke.

    The HTTP front's grants exist only with the runtime fabric on
    (``mcp_gateway.http_session.revoke_on_failed_start``); off, the start runs as on
    main. Read per call, so a start never chooses at import.
    """

    @functools.wraps(start)
    async def wrapper(runtime: Any, *args: Any, **kwargs: Any) -> Any:
        if runtime_fabric_on():
            from kiro_crew.mcp_gateway.http_session import (  # noqa: PLC0415 -- on only
                revoke_on_failed_start,
            )

            return await revoke_on_failed_start(start)(runtime, *args, **kwargs)
        return await start(runtime, *args, **kwargs)

    # Name the wrapper's code after the method, as the start's other wrappers do
    # (``mcp_reattempt.retried_over_loopback``): a coroutine's repr prints it.
    code = wrapper.__code__  # type: ignore[attr-defined]
    if hasattr(code, "co_qualname"):
        wrapper.__code__ = code.replace(  # type: ignore[attr-defined]
            co_name=start.__name__, co_qualname=start.__code__.co_qualname
        )
    return wrapper


@runtime_session_start
@retried_over_loopback
@revoked_on_failed_start
async def create_session(
    self: AcpRuntime,
    cwd: str | Path | None = None,
    agent: str | None = None,
    mcp_servers: list[dict[str, Any]] | None = None,
    crew_agent: str | None = None,
    member_session_key: str = "",
    session_key: str = "",
    channel_id: str = "",
    memory_mode: str = "persistent",
    kas_memory_mode: str | None = None,
    on_gate_acquired: Callable[..., None] | None = None,
    late_adopter: "Callable[[AcpSessionHandle], Awaitable[bool]] | None" = None,
    on_gate_queued: Callable[..., None] | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    bg_runtime_start: bool = False,
    member_context: bool | None = None,
    harness_options: Mapping[str, Any] | None = None,
    harness_state: Any = None,
    crew_web_port: int = 0,
    on_mode_set: Callable[[AcpSessionHandle], None] | None = None,
    phases: dict[str, float] | None = None,
) -> AcpSessionHandle:
    """Create a new ACP session on this runtime. Returns a session handle.

    ``crew_agent`` is the canonical Kiro Crew identity for THIS session;
    None falls back to the runtime's own (spawn-time or rekeyed) identity.

    ``member_context`` is whether THIS session runs as a Bot (crew member), which
    decides whether its member resource documents are projected. None falls back
    to the runtime's own value. Per session because a shared chat runtime's own
    value is the founding session's, not this one's.

    ``session_key`` is the Kiro Crew session that will OWN this ACP session.
    It is what makes the session's broker stubs resolvable as this session
    rather than as the runtime — see :meth:`_own_stub_session`. Empty when
    the owner is not known yet (a pooled worker claimed later), and the
    ``rekey()`` claim then carries the token.

    ``member_session_key`` marks a session that mounts session control and
    carries its session key: a crew member's DM session, or one of its
    conducting workers (``members.mounts_session_control``, the provider's
    test). The dashboard session-control server is mounted as a session-level
    entry (identity via ``KIROCREW_SESSION_KEY``), and the KAS wire agent's
    projection widens to grant its tools, the thread's set or the conducting
    worker's (``kas_agents.to_client_custom_agent``). The crew panel stays the
    thread's alone (``_mount_member_panel``). Empty — every other session —
    leaves both paths byte-identical to before.

    ``channel_id`` is the channel this session belongs to, and it reaches a
    MIRRORED host's ``mcpServers`` ELEMENTS rather than the process env: a
    codex stdio server starts from ``env_clear()`` plus an allowlist, so a
    server that reports its caller's channel can only learn it from the
    element. Empty — and unread — for a host with no mirror.

    ``session/new`` runs under a :class:`SessionStartGate`: the loop's one gate
    (``runtime_start.session_start_gate``) with the runtime fabric off, this
    runtime's own (``runtime_start.runtime_session_start_gate``) with it on.
    ``on_gate_queued(queue)`` fires
    immediately before the wait for a permit begins and
    ``on_gate_acquired(queue_wait_ms, queue)`` at gate EXIT, so the caller can
    PAUSE its own clock for exactly the span spent queued and resume it at
    acquisition: the queue wait is not start time. ``start_priority``
    orders this start in the gate's queue (rule: ``kiro_crew.start_priority``);
    the callbacks receive ``queue`` = :data:`START_QUEUE_SESSION_NEW`. On a ``session/new`` timeout the request
    is NOT abandoned: a :class:`StartCollector` keeps it for
    ``agent.start_collect_timeout_secs`` and either hands the late session
    to ``late_adopter`` (which returns True to keep it) or tears it down;
    the raised :class:`AcpSessionStartTimeout` carries that collector. The
    gate permit is released exactly once on every path.

    ``bg_runtime_start=True`` (only the shared ``_bg`` runtime's one-liner
    starts) takes the permit from the loop's separate one-permit ``_bg`` gate
    instead, so those starts never hold or queue for a user's permit
    (``runtime_start.bg_runtime_session_start_gate``). It also marks the handle
    ``crew_background``: nothing resumes a one-liner, so its teardown deletes the
    host's record (``AcpSessionHandle._cleanup_transcript``). And it records no
    adaptive-controller start sample, so a one-liner's latency or timeout never
    reads as host pressure.

    ``kas_memory_mode`` is the KAS local-memory mode this session states for
    itself (:mod:`kiro_crew.acp.kas_memory`), and ``""`` states none. ``None``
    leaves it to :func:`~kiro_crew.acp.kas_memory.runtime_memory_mode`. The mode
    actually sent is recorded on the handle; other harnesses never send one.

    ``on_mode_set(handle)`` is called once the session's mode is set, right
    before the MCP start wait, so a caller can send session writes the engine
    answers while that wait runs (the configured model). It must not wait: it
    starts its own task and awaits it after this returns. A config-option write
    such a task sends waits for its answer until that wait ends, if that is later
    than its own bound (``START_WAIT_END``). A late adoption never calls it.

    ``phases`` is the provider start's phase map. The start adds its own steps to it,
    inside the provider's ``session_new``: ``session_new.compose`` (building the
    request), ``.gate_wait`` (the start gate above), ``.rpc`` (the request and its
    answer), ``.mode`` (activating the agent) and ``.mcp_ready`` (the MCP readiness
    wait). Each step after composing is added in a ``finally``, so a start that fails
    keeps the steps it entered.
    """
    _t_prep = time.monotonic()
    turn_timing.lap_start("prep")
    _prep_window = turn_timing.prep_window_open()
    if memory_mode not in {"persistent", "incognito", "temporary"}:
        raise ValueError("Invalid session memory mode")
    if self._harness.per_session_state and harness_state is None:
        # A host whose sessions each carry their own setup (``harness_state`` is
        # how this call, made again below, carries it). Every other host reads
        # the flag and goes on (harness-parity H13).
        return await self._create_session_with_harness_state(
            cwd=cwd,
            agent=agent,
            mcp_servers=mcp_servers,
            crew_agent=crew_agent,
            member_session_key=member_session_key,
            session_key=session_key,
            channel_id=channel_id,
            memory_mode=memory_mode,
            kas_memory_mode=kas_memory_mode,
            on_gate_acquired=on_gate_acquired,
            late_adopter=late_adopter,
            on_gate_queued=on_gate_queued,
            start_priority=start_priority,
            bg_runtime_start=bg_runtime_start,
            member_context=member_context,
            harness_options=harness_options,
            crew_web_port=crew_web_port,
            on_mode_set=on_mode_set,
            phases=phases,
        )
    compose_t0 = time.monotonic()
    agent = await self._source_agent(agent)
    turn_timing.lap("prep", "_source_agent")
    if memory_mode != "persistent":
        # A mixed runtime cannot attribute every raw diagnostic frame to a
        # session. Latch recording off before session/new can emit a payload.
        self.recording_allowed = False
        self._stderr_lines.clear()
    if not self._initialized:
        raise AcpRuntimeError("Runtime not initialized — call spawn() first")
    # The effective agent, checked before anything is acquired: a session that names
    # no agent inherits the spawn agent, whose spec the spawn check saw only as it
    # stood then.
    await self._refuse_over_ceiling_start(agent or self._agent)
    turn_timing.lap("prep", "_refuse_over_ceiling_start")

    # Inject the shared gateway's broker stubs unless the caller supplied an
    # explicit list. A session-injected server outranks the same-named entry
    # in the agent spec, so this is what actually pools the servers — no file
    # is written anywhere. Empty when the gateway is disabled.
    # Resolved here rather than beside the params below, because a mirrored
    # host's projection needs it: an agent spec can live in the project, and
    # resolving a narrower spec set silently drops the ``tools`` allowlist that
    # spec declared. One call either way -- no path resolves it twice.
    session_work_dir = await self._session_work_dir(cwd)
    turn_timing.lap("prep", "_session_work_dir")
    denied_tools: frozenset[tuple[str, str]] = frozenset()
    zero_tools = False
    builtin_tools: tuple[str, ...] | None = None
    # Defined for every path, not just the array-building one: a caller that
    # supplied its own array never enters the block below, and the member
    # confirmation asks whether a MIRROR built this session's array.
    mirrored: Any = None
    mirrored_snapshot: Any = None
    # The Connection bridge snapshots the array below wrote, for shutdown.
    crew_bridged: list[str] = []
    consumed_spec: Any = None
    ref_spec: Any = None
    # The mcp.json servers the spec opts in to, read beside it in the pooled hop.
    mcp_json: tuple[str, ...] = ()
    # The servers the spec writer dropped for a command not found, read in the same hop.
    spec_dropped: tuple[PrunedServer, ...] = ()
    # The KAS crewmate worker's stub names, set beside its one overlay lookup.
    worker_stubs: frozenset[str] | None = None
    spec_side: frozenset[str] = frozenset()
    member_withheld = False
    if member_session_key:
        # circular import: members' module graph is heavy; resolved at call
        # time like the projection seams below.
        from kiro_crew.members import MEMBER_DISPATCH_SERVER

        # The operator's switch-off of the dashboard server, asked on THIS path
        # too. ``disabled`` has no per-tool or per-call spelling, so a harness
        # handed the server cannot refuse a call to it, and the ``tools``
        # allowlist that keeps a disabled server out of a projected array does
        # not reach an entry appended here. Only a member session reaches this
        # branch, so no other host gains a suspension point (H13). Asked before
        # the array is built, so a mirrored host's projection gives a crewmate
        # worker the conducting kit only on a start that mounts it, and keyed by
        # the session, so a worker's Bot's file is read as its spec reads it.
        member_withheld = await asyncio.to_thread(
            session_mcp_server_is_disabled,
            MEMBER_DISPATCH_SERVER,
            agent or self._agent,
            work_dir=_disable_check_scope(self.acp_backend, session_work_dir),
            session_key=session_key or "",
        )
        turn_timing.lap("prep", "to_thread_session_mcp_server_is_disabled")
    if mcp_servers is None:
        # A mirrored host takes its whole array from the mirror; every other host
        # takes the pooled stubs it always took. Which one is a synchronous
        # in-memory registry read, so the kiro path reaches a comparison and stops
        # rather than awaiting an adapter seam (H13). Both branches resolve their
        # own I/O off the event loop: the lookup stats/reads files, and blocking
        # the loop stalls every other session's I/O.
        if has_mirror(self.acp_backend):
            mirrored = await self._mirrored_session_mcp(
                agent,
                work_dir=session_work_dir,
                session_key=session_key,
                channel_id=channel_id,
                permission_surface_owned=(
                    harness_state is not None
                    and self._harness.permission_surface_owned(harness_state)
                ),
                session_control_mounted=bool(member_session_key) and not member_withheld,
                harness_state=harness_state,
            )
            turn_timing.lap("prep", "_mirrored_session_mcp")
        if mirrored is not None:
            mcp_servers = mirrored.servers
            # Its Connection bridges go with this handle's other snapshots.
            crew_bridged = list(mirrored.crew_bridged)
            stub_token = mirrored.stub_token
            denied_tools = mirrored.denied_tools
            zero_tools = mirrored.zero_tools
            builtin_tools = mirrored.builtin_tools
            mirrored_snapshot = mirrored.derived_spec_snapshot
            consumed_spec = mirrored.agent_spec
            ref_spec = mirrored.ref_spec
            spec_dropped = mirrored.spec_dropped
        else:
            pool_agent, launch_spec = self._pool_lookup(agent or self._agent)
            pooled, ref_spec, mcp_json, spec_dropped = await asyncio.to_thread(
                _pooled_session_servers_and_ref_spec,
                self._mcp_gateway_overlay,
                pool_agent,
                self.acp_backend,
                session_work_dir,
                launch_spec,
                session_key or "",
            )
            turn_timing.lap("prep", "to_thread__pooled_session_servers_and_ref_spec")
            # A start a person is waiting on: its stubs' server spawns go first
            # at the gateway daemon's spawn gate (``kiro_crew.start_priority``).
            # shortcut: a mirrored host's stubs are not stamped and stay background
            # there, because a mirror admits a Kiro Crew stub only with an ``env``
            # of exactly the session token; stamp them when the priority can
            # reach the stub without a second env pair.
            if runtime_fabric_on():
                from kiro_crew.acp.fabric_runtime_session_create import (  # noqa: PLC0415
                    placed_pooled_servers,
                )

                spec_side, pooled = await placed_pooled_servers(
                    self, pooled, agent or self._agent, start_priority, session_key or ""
                )
                turn_timing.lap("prep", "stamp_session_origin")
            else:
                pooled = attach_stub_start_priority(pooled, start_priority)
            mcp_servers = await self._unpooled_control_planes(
                pooled, agent or self._agent, session_work_dir
            )
            turn_timing.lap("prep", "_unpooled_control_planes")
            worker_stubs = _kas_worker_stub_names(
                self.acp_backend, pool_agent, session_key or "", pooled, spec_side
            )
            mcp_servers, stub_token = await self._own_stub_session(
                mcp_servers, session_key, session_work_dir
            )
            turn_timing.lap("prep", "_own_stub_session")
            # After the token stamp, so a label element never carries the token.
            mcp_servers = await self._session_label_elements(
                mcp_servers, agent or self._agent, session_work_dir, session_key
            )
            turn_timing.lap("prep", "_session_label_elements")
    else:
        # An explicit array is the caller's own composition (a mirror's
        # projection, a test double); it is not this method's to re-key, and it
        # carries no spec snapshot, so the unresolved-ref guard has nothing to
        # judge against and stays silent -- as the client does with no warmed
        # snapshot.
        stub_token = ""
    # Whether the member session-control entry is IN the array, the one fact
    # the context builder needs to teach the session_* tools truthfully.
    member_mounted = False
    # False for every non-member session, set without an awaited call so the
    # Kiro construction path is untouched by this capability (H13).
    panel_mounted = False
    if member_session_key:
        from kiro_crew.members import MEMBER_DISPATCH_SERVER, member_dispatch_session_server

        member_entry = (
            None
            if member_withheld
            else await asyncio.to_thread(
                member_dispatch_session_server, member_session_key, stub_token
            )
        )
        turn_timing.lap("prep", "to_thread_member_dispatch_session_server")
        member_mounted = member_entry is not None
        if member_entry is not None:
            # Session-level entries outrank same-named spec entries, so drop
            # any stub for the same server rather than registering it twice.
            mcp_servers = [e for e in mcp_servers if e.get("name") != member_entry["name"]] + [
                member_entry
            ]
        elif member_withheld:
            logger.warning(
                "member session %s: %s is switched off for this session "
                "(disabled), so session control is not mounted — the DM thread "
                "runs as plain chat; re-enable that server to restore it",
                member_session_key,
                MEMBER_DISPATCH_SERVER,
            )
        else:
            logger.warning(
                "member session %s: dashboard server unresolved — the DM "
                "thread runs as plain chat this session",
                member_session_key,
            )
        # INSIDE the member branch, like the mount above it: a session with no
        # member key reaches no part of this composition, so the Kiro
        # construction path gains no conditional, no awaited step and no new
        # failure mode from the panel capability (harness-parity H13).
        mcp_servers, panel_mounted = await self._mount_member_panel(
            mcp_servers,
            member_session_key=member_session_key,
            agent_name=agent or self._agent,
            session_work_dir=session_work_dir,
            stub_token=stub_token,
        )
        turn_timing.lap("prep", "_mount_member_panel")
        mcp_servers = await mount_member_goal_tools(
            self,
            mcp_servers,
            member_session_key=member_session_key,
            agent_name=agent or self._agent,
            session_work_dir=session_work_dir,
            stub_token=stub_token,
        )
        turn_timing.lap("prep", "mount_member_goal_tools")
    mirror_used = mirrored is not None
    if mirror_used:
        # Once, on the array as it will be sent: the member entries above replace
        # same-name projected ones, so issuing before them left those unserved.
        mcp_servers = _with_runtime_ipc_pickups(self, mcp_servers, stub_token)
    # The agent to run: an explicit request, else the runtime default. KAS
    # has no --agent spawn flag, so its default must be BOTH injected (below)
    # and activated (via set_mode after session/new); the kiro default is
    # already active from the --agent spawn.
    active_agent = agent or self._agent
    # Adapter-only seam: _kas_custom_agents returns None on the kiro backend,
    # so the kiro construction path gains no conditional, no new required
    # argument, and no new failure mode (harness-parity H13).
    kas_extras = await self._kas_custom_agents(
        active_agent,
        # The GRANT follows the same answer the mount does. This widening adds
        # ``@kirocrew-dashboard`` to the KAS agent's ``tools`` and merges the member
        # verbs into ``allowedTools``, which is an approval-free path: a grant that
        # outlived the withhold would leave the switched-off server both named and
        # pre-approved on the very session that is not mounting it.
        member_dispatch=bool(member_session_key) and not member_withheld,
        # Same rule, its own withhold: see _mount_member_panel, which answers
        # the mount and the grant together so the two cannot disagree.
        crew_panel=panel_mounted,
        session_key=session_key,
        session_cwd=session_work_dir,
        **({} if worker_stubs is None else {"worker_stub_names": worker_stubs}),
    )
    turn_timing.lap("prep", "_kas_custom_agents")
    kas_agents = kas_extras.custom_agents
    # The generation the wire payload was built from, or None when this host takes its
    # agent at spawn time. Consumed by the activation bracket below.
    payload_snapshot = kas_extras.derived_spec_snapshot
    # The vault identity the request goes out under, for the KAS catalog recorder;
    # read by the harness with the payload, ``""`` on every host but KAS.
    request_identity = kas_extras.vault_identity
    # The MCP servers the payload withholds part of the config from, for the new
    # chat's notice row; "" on every host but KAS.
    withheld_notice = kas_extras.withheld_credentials_notice
    # Crew's managed servers travel in the session-level array, the one
    # declaration site the captured 2.18.0 release honours over a same-named
    # global/workspace entry and 2.20.0 reports as the client's own (see
    # ``hoist_servers_for_session``). The kiro path returns None here and is
    # untouched.
    # Read BEFORE the hoist: it moves launcher entries (app servers, the agent's own
    # moved ones) out of the batch, and the recorded batch then lacks the snapshots
    # this projection wrote.
    # shortcut: a create that fails before the handle records these leaves them to the
    # boot sweep, as a failed KAS create leaves its batch.
    launch_snapshots = kas_env_launch.batch_snapshot_names(kas_agents) + crew_bridged
    # A worker stub whose server the payload's later read of the spec muted.
    mcp_servers = _drop_withdrawn_stubs(mcp_servers, kas_extras.withdrawn_stub_names)
    # Before the exclusion prune, so a held name KAS does not load anyway is dropped.
    mcp_servers = await self._hold_project_servers(
        mcp_servers, active_agent, session_work_dir, kas_agents
    )
    turn_timing.lap("prep", "_hold_project_servers")
    mcp_servers = without_excluded_stubs(mcp_servers, kas_agents)
    kas_agents, mcp_servers = hoist_servers_for_session(
        kas_agents,
        active_agent,
        mcp_servers,
        session_token=stub_token,
        managed_entries=kas_extras.managed_entries,
        app_launches=kas_extras.app_launches,
        user_servers=kas_extras.hoist_user_servers,
        registry_pointers=kas_extras.hoist_registry_pointers,
    )
    if self.acp_backend == ACP_BACKEND_KAS and runtime_fabric_on():
        # KAS shares a stdio server two sessions declare identically: each session's own
        # differ (``kas_mcp_session_scope``) and carry its lists now (``kas_mcp_list_ask``).
        from kiro_crew.acp.kas_mcp_list_ask import scoped_current  # noqa: PLC0415 -- on only

        kas_agents, mcp_servers = await scoped_current(kas_agents, mcp_servers, session_key)
        turn_timing.lap("prep", "scoped_current")
    # The host's last word on its own tool surface. A host that reads an
    # agent spec passes the list straight back; one that has nothing else
    # describing its tools narrows it to the transports it advertised at
    # handshake, because a single unsupported element can cost the whole
    # session/new rather than that one server.
    # Bound ONCE and threaded to every consumer that means "what this session
    # was sent": the request, the stall diagnostic, the session report and the
    # unresolved-ref guard. The pre-filter roster is not that; a host that
    # narrows its array would otherwise be reported as having been sent servers
    # the wire never carried, and the guard would judge refs against them.
    await self._write_remote_token()
    turn_timing.lap("prep", "_write_remote_token")
    # A host that fails or silently loses a server whose command cannot start
    # gets the array without it (the ``AcpClient`` prune, one routine); every
    # other host makes no call.
    pruned = None
    if self.acp_backend in ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP:
        pruned = await prune_session_servers(self.acp_backend, mcp_servers)
        turn_timing.lap("prep", "prune_session_servers")
        mcp_servers = pruned.kept
    wire_servers = self._remote_session_servers(
        self._harness.session_mcp_servers(mcp_servers, agent_capabilities=self._agent_capabilities)
    )
    # A sub-agent the workspace cannot hold to its own rules is left out and named.
    remote_notices: list[str] = []
    registered = len(kas_agents or ())
    kas_agents = self._remote_workspace_agents(
        kas_agents, wire_servers, active_agent=active_agent, notices_out=remote_notices
    )
    if len(kas_agents or ()) < registered:
        # A pooled stub only a left-out target loaded leaves with it. Wrapped again so
        # a mcp.json server named like the workspace server cannot take its entry along.
        wire_servers = self._remote_session_servers(
            without_excluded_stubs(wire_servers, kas_agents)
        )
    withheld_notice = "\n\n".join(n for n in (withheld_notice, *remote_notices) if n)
    # Before the request: under an MCP registry the engine reaches Crew's
    # loopback site for these while it serves session/new (kas_registry_loopback).
    kas_registry_loopback.register(
        self.pid,
        wire_servers,
        str(session_work_dir),
        started=getattr(self, "_start_time", None),
        channel_id=channel_id,
    )
    if crew_web_port:
        # The start the engine's sandbox rule refused, sent again: the engine
        # starts no process for a web entry, it connects to the same site.
        wire_servers = kas_registry_loopback.web_entries(
            self.pid,
            wire_servers,
            str(session_work_dir),
            crew_web_port,
            started=getattr(self, "_start_time", None),
            channel_id=channel_id,
        )
    from kiro_crew.acp import kas_memory

    kas_memory_mode = kas_memory.runtime_memory_mode(self.acp_backend, kas_memory_mode)
    turn_timing.lap("prep", "runtime_memory_mode")
    # KAS's own workflow surface, for a dashboard chat the operator opted in
    # (kiro_crew.kas_workflows.chat). Only a runtime with a workflow sink can
    # route the runs it would start, so no sink means the setting stays off.
    # The agent's allowlist filters KAS's native tools too, so the wire copy
    # of the active agent names the workflow tools the setting turns on.
    # Asked only on a harness that brings the engine (Kiro Agent): every other
    # harness's start is the one it was without workflows (harness-parity H13).
    native_workflows = self._acp_backend in ACP_BACKENDS_NATIVE_WORKFLOWS
    kas_wants = native_workflows and await kas_chat_wants_workflows(session_key)
    turn_timing.lap("prep", "kas_workflows")
    kas_workflows_on = self._workflow_sink is not None and kas_wants
    params = build_session_new_params(
        session_work_dir,
        mcp_servers=wire_servers,
        kas_custom_agents=(
            kas_with_workflow_tools(kas_agents, active_agent) if kas_workflows_on else kas_agents
        ),
        kas_memory_mode=kas_memory_mode,
    )
    if native_workflows and kas_is_chat_session_key(session_key):
        # A chat's start states the setting, on or off: KAS saves it on the
        # session record and keeps it on any later load that states none.
        params = with_client_meta_settings(params, kas_workflow_settings(kas_workflows_on))
    # The host's last word on the request and on the agent it activates
    # (harness-parity H13): every served host returns both unchanged, except
    # that KAS names the customAgents batch's first entry, the session's own
    # agent, as _meta.kiro.modeId on session/new, and codex asks its adapter to
    # wait for the array's MCP startup (_meta.mcpStartupAwaitTimeoutMs).
    params, agent = self._harness.session_request(
        METHOD_SESSION_NEW, params, agent, agent_capabilities=self._agent_capabilities
    )
    if harness_state is not None:
        # What this session enforces, from the spec its array was projected from.
        await self._harness.adopt_session_spec(
            harness_state,
            consumed_spec if isinstance(consumed_spec, dict) else None,
            crew_wrapped=self._sandbox_wrapped_by_crew,
        )
        turn_timing.lap("prep", "adopt_session_spec")
        # This session's own envelope, built after the array it travels with.
        meta = self._harness.session_meta(
            harness_state,
            wire_servers,
            zero_tools=zero_tools,
            builtin_tools=builtin_tools,
            stub_token=stub_token,
        )
        if meta is not None:
            params["_meta"] = {**(params.get("_meta") or {}), **meta}
    if self.acp_backend in ACP_BACKENDS_SEED_LOCAL_SETTINGS:
        from kiro_crew.agent_sdk.project_mcp_holds import hold_session_params

        params = await hold_session_params(self.acp_backend, active_agent, params)
        turn_timing.lap("prep", "hold_session_params")
    # The policy the session was actually asked for, which KAS must acknowledge.
    kas_memory_mode = kas_memory.sent_memory_mode(params)

    projected_sources: dict[str, str] = {}
    if self._member_context if member_context is None else member_context:
        from kiro_crew.member_essential_context import (
            global_always_steering_documents,
            projected_resource_documents,
            workspace_native_documents,
        )

        for definition in kas_agents or ():
            if definition.get("id") == active_agent:
                projected_sources.update(
                    await asyncio.to_thread(
                        projected_resource_documents, definition, str(session_work_dir)
                    )
                )
                turn_timing.lap("prep", "to_thread_projected_resource_documents")
                # The KAS engine that registered the agent also loads the global
                # steering tree, the workspace AGENTS.md and the workspace
                # steering tree itself, whatever the inheritance setting says
                # (kas_steering.inheritance_off_notice). A harness that registers
                # no agent records none of it.
                if self.acp_backend == ACP_BACKEND_KAS:
                    projected_sources.update(
                        await asyncio.to_thread(global_always_steering_documents)
                    )
                    turn_timing.lap("prep", "to_thread_global_always_steering_documents")
                    projected_sources.update(
                        await asyncio.to_thread(workspace_native_documents, str(session_work_dir))
                    )
                    turn_timing.lap("prep", "to_thread_workspace_native_documents")

    budget = await self._session_start_budget()
    turn_timing.lap("prep", "_session_start_budget")
    turn_timing.phase("session_prep", (time.monotonic() - _t_prep) * 1000.0)
    turn_timing.prep_window_close(_prep_window)
    # KAS itself holds session/new while a server the array asks it to wait for
    # connects; only that request's own timeout grows by it.
    session_new_budget = budget + waited_start_secs(params)
    _add_start_phase(phases, "session_new.compose", compose_t0)
    gate_t0 = time.monotonic()
    # The init scope opens BEFORE the admission gate, not after: the gate's
    # queue is unbounded in practice, and ``has_active_or_initializing_
    # sessions`` is the predicate every recycle and displacement decision
    # asks -- a runtime whose claim is still queued behind the gate must
    # already read as busy, or a concurrent spawn-identity displacement
    # pass sees it idle and kills it under the claim. A gate failure or a
    # cancellation landing in the wait closes the scope on the way out.
    self._session_inits_in_flight += 1
    try:
        # Gate BEFORE the request goes out, released exactly once: on success
        # right after the answer (the rest of session setup is not what the
        # gate protects), on a timeout by the collector that now owns the
        # request, on any other failure here.
        # With the runtime fabric off, the loop's one gate, as before the
        # per-runtime gate existed (``runtime_start.session_start_gate``).
        if bg_runtime_start:
            gate = await runtime_start.bg_runtime_session_start_gate()
        elif runtime_fabric_on():
            gate = runtime_start.runtime_session_start_gate(self)
        else:
            gate = await runtime_start.session_start_gate()
        notify_start_queue(logger, on_gate_queued, START_QUEUE_SESSION_NEW)
        permit = await gate.acquire(start_priority)
        try:
            notify_start_queue(
                logger, on_gate_acquired, permit.queue_wait_ms, START_QUEUE_SESSION_NEW
            )
        except BaseException:
            permit.release()
            raise
    except BaseException:
        self._finish_session_init("")
        raise
    finally:
        _add_start_phase(phases, "session_new.gate_wait", gate_t0)
    session_id = ""
    # Start latency is measured from gate EXIT: the queue wait is admission's
    # cost, not the runtime's, and the adaptive controller reads these
    # samples for its ``start_latency`` / ``timeouts`` signals.
    start_t0 = time.monotonic()

    def record_start_sample(*, ok: bool, attributable_timeout: bool = False) -> int:
        # A ``_bg`` one-liner has its own gate and no user work: its stall is not host pressure.
        if bg_runtime_start:
            return 0
        return runtime_start._record_session_start(
            start_t0, ok=ok, attributable_timeout=attributable_timeout
        )

    # This start's own app snapshot, before anything of it can outlive the call.
    capture_start_snapshot(session_key)
    # Wall time the request went out, for the session-open mount check.
    request_sent_at = time.time()
    # The skill views the request goes out with, for Guard (A): an alias the host
    # was asked with and did not list is a spec kiro-cli refused.
    views_before_request = _adopted_aliases(self)
    try:
        try:
            resp = await _kept_to_its_end(
                self,
                self._send_and_await(METHOD_SESSION_NEW, params, timeout=session_new_budget),
                harness_state,
            )
        except AcpRuntimeError as first_refusal:
            # An organization-policy advisory refused the model and named one it
            # serves: a host that adopts a model (claude) is asked again, with this
            # session's envelope rebuilt on it. The host names a served pin first
            # and the offered model after that pin is refused, so a start is
            # re-sent at most twice. Any other error stands.
            refusal = first_refusal
            for attempt in range(_SUBSTITUTION_RESENDS):
                substitute = _substitute_model_from_advisory(getattr(refusal, "rpc_error", None))
                owned_before = harness_state is not None and self._harness.permission_surface_owned(
                    harness_state
                )
                if (
                    harness_state is None
                    or not substitute
                    or not await self._harness.adopt_substituted_model(harness_state, substitute)
                ):
                    raise refusal
                if owned_before and not self._harness.permission_surface_owned(harness_state):
                    # The re-seed found Crew's settings file replaced: the array this
                    # start carries was authorized under a surface Crew does not govern
                    # now, so it is not sent again (as the per-chat client refuses a
                    # fresh conversation in this case).
                    raise AcpRuntimeError(
                        "the session's settings file was replaced; start the chat again"
                    ) from refusal
                meta = self._harness.session_meta(
                    harness_state,
                    wire_servers,
                    zero_tools=zero_tools,
                    builtin_tools=builtin_tools,
                    stub_token=stub_token,
                )
                if meta is not None:
                    params["_meta"] = {**(params.get("_meta") or {}), **meta}
                views_before_request = _adopted_aliases(self)
                try:
                    resp = await _kept_to_its_end(
                        self,
                        self._send_and_await(
                            METHOD_SESSION_NEW, params, timeout=session_new_budget
                        ),
                        harness_state,
                    )
                    break
                except AcpRuntimeError as retry_refusal:
                    if attempt == _SUBSTITUTION_RESENDS - 1:
                        raise
                    refusal = retry_refusal
        session_id = str(resp.get("sessionId") or "")
        turn_timing.phase("session_new_rpc", (time.monotonic() - start_t0) * 1000.0)
        permit.release()
        if not session_id:
            # One failed start, one sample: the ``except`` below records it.
            raise AcpRuntimeError(f"session/new did not return sessionId: {resp}")
        record_start_sample(ok=True)
    except AcpRuntimeDead as exc:
        permit.release()
        record_start_sample(ok=False)
        # Runtime death wakes every pending request with the same exception, so
        # only the failed session start may carry attribution. Its own tag, not
        # ``session_start_failed``: a death feeds the self-wake start streak but
        # keeps the plain error card and Resume a human chat has on main.
        start_exc = copy(exc)
        setattr(start_exc, "session_start_died", True)
        raise start_exc from exc.__cause__
    except AcpFrameTooLarge as exc:
        # The reply was dropped as oversize: a start that failed, never one
        # a retry fixes. Tagged like a stalled start so a self-driving caller
        # counts the streak and backs off instead of re-issuing session/new.
        # Cleaned up exactly like the catch-all below, which this arm precedes.
        exc.session_start_failed = True
        permit.release()
        record_start_sample(ok=False)
        raise
    except AcpRequestTimeout as exc:
        # A start that outlived its budget is the congestion signal the
        # controller keys its decrease on (attributable timeout).
        sample = record_start_sample(ok=False, attributable_timeout=True)
        # Read the staged MCP reports before the finally below clears them.
        stalled = self._session_start_stalled(exc, METHOD_SESSION_NEW, wire_servers)
        collector = self._collect_late_start(
            exc,
            permit,
            agent=agent,
            crew_agent=crew_agent,
            kas_agents=kas_agents,
            shipped_helper_parent=getattr(kas_extras, "shipped_helper_parent", ""),
            mcp_servers=wire_servers,
            budget=budget,
            stub_token=stub_token,
            denied_tools=denied_tools,
            zero_tools=zero_tools,
            mirrored_snapshot=mirrored_snapshot,
            consumed_spec=consumed_spec,
            mirror_used=mirror_used,
            ref_spec=ref_spec,
            scope=getattr(mirrored, "ref_scope", (None, False)),
            mcp_json=mcp_json,
            pruned=pruned,
            spec_dropped=spec_dropped,
            withheld=getattr(kas_extras, "withheld_servers", ())
            or (mirrored.withheld if mirrored is not None else ()),
            active_agent=active_agent,
            session_work_dir=session_work_dir,
            projected_sources=projected_sources,
            payload_snapshot=payload_snapshot,
            # A late session would start without its own pin or seed (both end
            # with this failed start), so a host with per-session state has it
            # torn down rather than adopted.
            late_adopter=None if harness_state is not None else late_adopter,
            kas_memory_mode=kas_memory_mode,
            memory_mode=memory_mode,
            session_key=session_key,
            member_dispatch_mounted=member_mounted,
            request_sent_at=request_sent_at,
            views_before_request=views_before_request,
            request_identity=request_identity,
            launch_snapshots=launch_snapshots,
            withheld_notice=withheld_notice,
            prereg_clients=getattr(kas_extras, "mcp_prereg_clients", None),
        )
        if collector is None:
            permit.release()
        raise AcpSessionStartTimeout(
            str(stalled), collector=collector, start_sample=sample
        ) from exc
    except BaseException:
        permit.release()
        record_start_sample(ok=False)
        raise
    finally:
        _add_start_phase(phases, "session_new.rpc", start_t0)
        buffered_init = self._finish_session_init(session_id)

    # session/new succeeded: the session exists on the host and, until the
    # handle is returned, nothing else records its id. Any exit before then,
    # a cancellation included, tears it down. ``terminate_session`` discards the
    # id, so an arm inside that already tore it down is not repeated. Shielded
    # so a second cancel cannot skip the host-side teardown.
    try:
        if harness_state is not None:
            self._session_harness_states[session_id] = harness_state
        # Unclaimed from here, not only once the handle is built: a refused
        # memory acknowledgement or a failed or cancelled pin below must still
        # reach the shielded close.
        self._unclaimed_new_sessions.add(session_id)
        kas_memory.require_memory_ack(resp, kas_memory_mode)
        if harness_state is not None or self._harness.checks_stateless_session_start:
            # Before the handle exists, so a session the host refuses never
            # reaches a caller. Its own refusal ends only this session.
            await self._harness.after_session_start(
                harness_state,
                session_id,
                resp,
                send_request=lambda method, req: self._send_and_await(method, req, timeout=budget),
                close_session=lambda: self.terminate_session(session_id),
                agent_version=self._agent_version,
            )
        handle = await self._finish_create_session(
            session_id,
            resp,
            buffered_init=buffered_init,
            memory_mode=memory_mode,
            kas_memory_mode=kas_memory_mode,
            agent=agent,
            crew_agent=crew_agent,
            kas_agents=kas_agents,
            shipped_helper_parent=getattr(kas_extras, "shipped_helper_parent", ""),
            mcp_servers=wire_servers,
            budget=budget,
            stub_token=stub_token,
            denied_tools=denied_tools,
            zero_tools=zero_tools,
            mirrored_snapshot=mirrored_snapshot,
            consumed_spec=consumed_spec,
            mirror_used=mirror_used,
            ref_spec=ref_spec,
            scope=getattr(mirrored, "ref_scope", (None, False)),
            mcp_json=mcp_json,
            pruned=pruned,
            spec_dropped=spec_dropped,
            withheld=getattr(kas_extras, "withheld_servers", ())
            or (mirrored.withheld if mirrored is not None else ()),
            active_agent=active_agent,
            session_work_dir=session_work_dir,
            projected_sources=projected_sources,
            payload_snapshot=payload_snapshot,
            session_key=session_key,
            member_dispatch_mounted=member_mounted,
            request_sent_at=request_sent_at,
            views_before_request=views_before_request,
            request_identity=request_identity,
            launch_snapshots=launch_snapshots,
            withheld_notice=withheld_notice,
            start_priority=start_priority,
            prereg_clients=getattr(kas_extras, "mcp_prereg_clients", None),
            on_mode_set=on_mode_set,
            phases=phases,
            # Only a host that re-injects compares it; every other host computes none.
            mcp_fingerprint=(
                projection_fingerprint(
                    params,
                    stub_token,
                    projection=kas_agents,
                    spec=ref_spec,
                    prereg_clients=getattr(kas_extras, "mcp_prereg_clients", None),
                    vault_identity=request_identity,
                    member_mounted=member_mounted,
                    helper_parent=getattr(kas_extras, "shipped_helper_parent", ""),
                )
                if self.acp_backend in ACP_BACKENDS_MCP_WIRE_REINJECT
                else ""
            ),
        )
        if harness_state is not None:
            # What the host's own setup decided that the handle enforces.
            self._harness.bind_session_handle(harness_state, handle)
        if bg_runtime_start:
            handle.crew_background = True
    except BaseException:
        if session_id in self._unclaimed_new_sessions:
            await asyncio.shield(self.terminate_session(session_id))
        if (
            harness_state is not None
            and self._session_harness_states.pop(session_id, None) is not None
        ):
            await self._harness.end_session(harness_state)
        raise
    # After the ``try``: a line about a ready session never ends it.
    _log_mcp_settle_times(self, session_id, start_t0)
    return handle


async def _create_session_with_harness_state(self: AcpRuntime, **kwargs: Any) -> AcpSessionHandle:
    """:meth:`create_session` on a host that prepares each session itself.

    The host's :meth:`~HarnessAdapter.prepare_session` runs first, in the
    session's own working directory, and the start then runs with that state.
    A start that fails at any step before the session is recorded releases the
    state here; once recorded, the session's teardown releases it.
    """
    agent = await self._source_agent(kwargs["agent"])
    work_dir = await self._session_work_dir(kwargs["cwd"])
    state = await self._harness.prepare_session(
        work_dir=work_dir,
        agent=agent or self._agent,
        model=self._model or "",
        session_key=kwargs["session_key"],
        channel_id=kwargs["channel_id"],
        memory_mode=kwargs["memory_mode"],
        options=kwargs.get("harness_options"),
    )
    try:
        return await self.create_session(**kwargs, harness_state=state)
    except BaseException:
        if state not in self._session_harness_states.values():
            await self._harness.end_session(state)
        raise


def _adopted_aliases(runtime: AcpRuntime) -> dict[str, str]:
    """A copy of the adopted skill views' aliases, ``{}`` with none adopted."""
    projection = getattr(runtime, "_native_skill_projection", None)
    return dict(getattr(projection, "aliases", None) or {})


def _collect_late_start(
    self: AcpRuntime,
    exc: AcpRequestTimeout,
    permit: StartPermit,
    *,
    agent: str | None,
    crew_agent: str | None,
    kas_agents: Any,
    mcp_servers: list[dict[str, Any]],
    budget: float,
    stub_token: str,
    denied_tools: frozenset[tuple[str, str]],
    zero_tools: bool = False,
    mirrored_snapshot: Any,
    shipped_helper_parent: str = "",
    consumed_spec: Any = None,
    mirror_used: bool = False,
    ref_spec: Any,
    scope: tuple[tuple[str, ...] | None, bool] = (None, False),
    mcp_json: tuple[str, ...] = (),
    pruned: PruneResult | None = None,
    spec_dropped: tuple[PrunedServer, ...] = (),
    withheld: tuple[tuple[str, str], ...] = (),
    active_agent: str,
    session_work_dir: str | Path,
    projected_sources: dict[str, str],
    payload_snapshot: Any,
    late_adopter: "Callable[[AcpSessionHandle], Awaitable[bool]] | None",
    kas_memory_mode: str = "",
    memory_mode: str = "persistent",
    session_key: str = "",
    member_dispatch_mounted: bool = False,
    request_sent_at: float | None = None,
    views_before_request: Mapping[str, str] | None = None,
    request_identity: str = "",
    launch_snapshots: list[str] | None = None,
    withheld_notice: str = "",
    prereg_clients: Mapping[str, Any] | None = None,
) -> StartCollector | None:
    """Hand a timed-out ``session/new`` to a :class:`StartCollector`.

    None when the request never went out (a patched or pre-wire failure
    leaves no ``req_id`` on the exception): there is nothing to own, and
    the caller releases the permit itself. The collector's cleanup budget
    is read from the live snapshot when armed, else the cached value from
    the last off-loop resolve (default 300s) -- a collector is created on
    the timeout path and must not block on disk there.
    """
    req_id = getattr(exc, "req_id", None)
    future = getattr(exc, "adopted_future", None)
    if req_id is None or future is None:
        return None
    # Hand the permit over only while the gate still has a reserved slot for
    # a start that has not gone out. Denied, the permit is released here and
    # the collector gets none -- it keeps owning the request either way, so
    # the late session is still adopted or torn down; what it stops doing is
    # holding a permit for up to ``start_collect_timeout_secs`` that a fresh
    # session/new is queued behind (see _COLLECTOR_PERMIT_HEADROOM).
    collector_permit: StartPermit | None = permit
    if not permit.hold_for_collector():
        permit.release()
        collector_permit = None
        logger.warning(
            "acp_startup_stage stage=session_new outcome=gate_permit_returned "
            "req_id=%d collector_holds=%d ceiling=%d -- the collecting "
            "population already holds the gate's collector budget, so this "
            "permit is released instead of parked",
            int(req_id),
            permit._gate.collector_holds,
            permit._gate.collector_hold_ceiling,
        )
    timeout = getattr(self, "_start_collect_timeout", None)
    if timeout is None:
        snap = live.snapshot()
        try:
            timeout = (
                max(10.0, float(snap.agent.start_collect_timeout_secs))
                if snap is not None
                else _START_COLLECT_TIMEOUT_DEFAULT
            )
        except Exception:
            timeout = _START_COLLECT_TIMEOUT_DEFAULT
    collector = StartCollector(
        self,
        int(req_id),
        future,
        permit=collector_permit,
        timeout=timeout,
        context={"agent": agent or "", "crew_agent": crew_agent or ""},
        memory_mode=memory_mode,
    )
    # Seeded and registered with no await in between, so the reader loop
    # cannot stage a frame into only one of the two holders: what this start
    # already staged is copied here, and everything from now on is handed to
    # the collector as well as to any init still in flight. The caller's
    # ``finally`` closes the in-flight scope a moment from now and clears that
    # deque; the collector's copy is what survives to be claimed.
    collector.seed_init_frames(self._pending_init_notifications)
    if late_adopter is not None:

        async def _adopt(session_id: str, resp: dict[str, Any]) -> bool:
            from kiro_crew.acp import kas_memory

            kas_memory.require_memory_ack(resp, kas_memory_mode)
            handle = await self._finish_create_session(
                session_id,
                resp,
                buffered_init=collector.take_init_frames(session_id),
                memory_mode=memory_mode,
                kas_memory_mode=kas_memory_mode,
                agent=agent,
                crew_agent=crew_agent,
                kas_agents=kas_agents,
                shipped_helper_parent=shipped_helper_parent,
                mcp_servers=mcp_servers,
                budget=budget,
                stub_token=stub_token,
                denied_tools=denied_tools,
                zero_tools=zero_tools,
                mirrored_snapshot=mirrored_snapshot,
                consumed_spec=consumed_spec,
                mirror_used=mirror_used,
                ref_spec=ref_spec,
                scope=scope,
                mcp_json=mcp_json,
                pruned=pruned,
                spec_dropped=spec_dropped,
                withheld=withheld,
                active_agent=active_agent,
                session_work_dir=session_work_dir,
                projected_sources=projected_sources,
                payload_snapshot=payload_snapshot,
                session_key=session_key,
                member_dispatch_mounted=member_dispatch_mounted,
                request_sent_at=request_sent_at,
                views_before_request=views_before_request,
                request_identity=request_identity,
                launch_snapshots=launch_snapshots,
                withheld_notice=withheld_notice,
                prereg_clients=prereg_clients,
            )
            # A declining (or raising) adopter answers False and the
            # collector performs the one teardown, unless a refusal arm in
            # the tail above already closed the session.
            # This owner is type-checked before the class that binds it, so mypy checks
            # the closure on its own and loses the ``late_adopter is not None`` narrowing.
            return bool(await late_adopter(handle))  # type: ignore[misc]

        collector.adopt(_adopt)
    self._start_collectors[int(req_id)] = collector
    collector.session_key = current_start_key()  # a Bot chat's start, else ""
    logger.warning(
        "acp_startup_stage stage=session_new outcome=collecting req_id=%d "
        "collect_budget_s=%g priority=%s gate_active=%d gate_queued=%d %s",
        int(req_id),
        timeout,
        permit.priority.value,
        *permit.gate_counts(),
        permit.gate_state(),
    )
    return collector.start()


async def _teardown_late_session(self: AcpRuntime, session_id: str) -> None:
    """Tear down a session that arrived after its caller gave up.

    Per-session teardown only (the harness's cancel/terminate verb plus the
    local unregister); the shared runtime and its other sessions are never
    touched. A dead runtime has nothing to tear down.
    """
    if self._dead or self._process is None:
        return
    # A late ``session/new`` answer nobody adopted: nothing records the id.
    self._unclaimed_new_sessions.add(session_id)
    await self.terminate_session(session_id)


def start_collectors(self: AcpRuntime) -> list[StartCollector]:
    """Live collectors, for diagnostics and tests."""
    return list(self._start_collectors.values())


async def _finish_create_session(
    self: AcpRuntime,
    session_id: str,
    resp: dict[str, Any],
    *,
    buffered_init: list[JsonRpcMessage],
    agent: str | None,
    crew_agent: str | None,
    kas_agents: Any,
    mcp_servers: list[dict[str, Any]],
    budget: float,
    stub_token: str,
    denied_tools: frozenset[tuple[str, str]],
    zero_tools: bool = False,
    mirrored_snapshot: Any,
    shipped_helper_parent: str = "",
    consumed_spec: Any = None,
    mirror_used: bool = False,
    ref_spec: Any,
    scope: tuple[tuple[str, ...] | None, bool] = (None, False),
    mcp_json: tuple[str, ...] = (),
    pruned: PruneResult | None = None,
    spec_dropped: tuple[PrunedServer, ...] = (),
    withheld: tuple[tuple[str, str], ...] = (),
    active_agent: str,
    session_work_dir: str | Path,
    projected_sources: dict[str, str],
    payload_snapshot: Any,
    memory_mode: str = "persistent",
    kas_memory_mode: str = "",
    session_key: str = "",
    member_dispatch_mounted: bool = False,
    request_sent_at: float | None = None,
    views_before_request: Mapping[str, str] | None = None,
    request_identity: str = "",
    launch_snapshots: list[str] | None = None,
    withheld_notice: str = "",
    start_priority: StartPriority = StartPriority.BACKGROUND,
    prereg_clients: Mapping[str, Any] | None = None,
    on_mode_set: Callable[[AcpSessionHandle], None] | None = None,
    phases: dict[str, float] | None = None,
    mcp_fingerprint: str = "",
) -> AcpSessionHandle:
    """Everything after a successful ``session/new``: queue, handle, mode, drain.

    Shared by the direct path and a late adoption through
    :class:`StartCollector`. ``buffered_init`` comes from whichever holder
    staged the frames while this id was unknown: the runtime's in-flight
    scope on the direct path, the collector on an adoption. *prereg_clients*
    (``SessionExtras.mcp_prereg_clients``) go to the engine before the session
    is claimed (``kas_client_secret.deliver_prereg_clients``). *phases* takes the
    ``session_new.mode`` and ``.mcp_ready`` steps (:func:`create_session`); an
    adoption passes none.
    """
    _t_register = time.monotonic()
    # Register the session's queue, and its MCP report with it: no await in
    # between, so a frame that reaches the queue has reached the report.
    report = self._open_mcp_report(session_id, mcp_servers)
    # What Crew left out of the array failed: the prune's servers, and the spec
    # writer's drops, which no array carries. A late adoption records them too.
    record_pruned(
        report,
        (*(pruned.pruned if pruned is not None else ()), *spec_dropped),
        pruned.omitted if pruned is not None else 0,
    )
    # What the projection decided not to hand this session, with why. On a mirrored
    # host a registry record waits only where the host can start the server itself.
    report.record_withheld(
        withheld,
        wait_for_host=not mirror_used or registry_record_waits(self.acp_backend, session_key),
    )
    # Which servers it sent as client-credentials ones, read off the sent entry.
    report.record_client_credentials(client_credentials_names(kas_agents, active_agent))
    # A host with per-session state (claude) can start a turn on its own, and on
    # KAS a request routed while no turn reads opens one; such a queue tells the
    # handle (``session_handle_agent_turns``).
    queue: asyncio.Queue[JsonRpcMessage | None] = new_session_queue(self)
    self._session_queues[session_id] = queue
    self._session_cwds[session_id] = str(session_work_dir)
    for msg in buffered_init:
        queue.put_nowait(msg)
        self._fold_mcp_frame(session_id, msg)
    # Unclaimed until the handle is returned: every refusal arm below tears
    # the session down, and with no handle out nothing could reopen it.
    self._unclaimed_new_sessions.add(session_id)

    # Resolve the watchdog snapshot OFF the loop before constructing the
    # handle: the load is config file reads + jsonschema validation on a
    # config change, and the handle constructor is synchronous. The crew
    # identity is canonical (a cfg.agents key) — the kiro ``agent`` name
    # is a different namespace and is not stored on the handle.
    _crew = crew_agent if crew_agent is not None else self._crew_agent
    _wd = await asyncio.to_thread(_load_watchdog_settings, _crew)
    handle = AcpSessionHandle(
        session_id=session_id,
        queue=queue,
        runtime=self,
        watchdog=_wd,
        crew_agent=_crew,
        session_key=session_key,
        bound_cwd=str(session_work_dir),
        mcp_report=report,
    )
    handle.memory_mode = memory_mode
    handle.kas_memory_mode = kas_memory_mode
    handle.minted_session_id = session_id
    # The token this session's stubs carry, so a later claim (warm-pool
    # rekey) can name THIS session instead of every session on the runtime.
    handle.stub_session_token = stub_token
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.http_session import note_http_session  # noqa: PLC0415

        note_http_session(self, getattr(handle, "session_id", ""), stub_token)
    # The set the request carried, for a live MCP re-inject; "" on an adoption.
    handle.mcp_projection_fingerprint = mcp_fingerprint
    # A later load of this session then replaces its loopback record, not adds one.
    kas_registry_loopback.name_session(stub_token, session_id)
    handle.member_dispatch_mounted = member_dispatch_mounted
    # The projection's client obligation, on the driver that answers this
    # session's permission requests. Empty for a host with no mirror and for a
    # caller-supplied array, and the handle's check is a no-op on empty.
    handle.spec_denied_tools = denied_tools
    # The same parse's ``"tools": []`` answer: the handle then refuses every
    # permission request this session raises.
    handle.spec_zero_tools = zero_tools
    # The spec the array was built from, for a member session's loaded-check.
    handle.consumed_agent_spec = consumed_spec
    handle.mirror_used = mirror_used
    # What the registered agent batch grants, recorded by the harness that
    # registered one; a host that took its agent at spawn time records nothing.
    self._harness.record_session_projection(handle, kas_agents, active_agent, shipped_helper_parent)
    # The snapshot names this projection wrote, for shutdown. session/new hoists
    # builtin app servers, which do start through the launcher, and may hoist the
    # agent's own, any of which may too, so the names are read from the batch
    # before that hoist (``create_session``); a caller that passes none falls back
    # to the batch as registered.
    if launch_snapshots is None:
        launch_snapshots = kas_env_launch.batch_snapshot_names(kas_agents)
    handle.kas_launch_snapshots.extend(launch_snapshots)
    # The servers the payload sent without part of their env or headers, for the
    # session-start notice; "" on a host that sends no payload.
    handle.kas_withheld_credentials_notice = withheld_notice
    if self._kas_telemetry_sent is not None:
        handle.kas_telemetry_notice = await asyncio.to_thread(
            kas_cli_settings.session_telemetry_notice, self._kas_telemetry_sent, session_work_dir
        )
    if self._mirrored_spec_check_needed(mirrored_snapshot):
        await self._require_unchanged_mirrored_spec(session_id, mirrored_snapshot)

    # The vault identity the request went out under, read by the KAS catalog
    # recorder inside ``store_session_config``; see the handle's field.
    handle.request_vault_identity = request_identity
    # Populate state from session/new response (configOptions, available models)
    handle.store_session_config(resp)
    # A backend whose served list is the authority on what it accepts feeds
    # that list into the cross-session advertised-model cache and persists it
    # off the loop, so the picker keeps it after this session is gone. Gated
    # HERE rather than inside the methods so the first-class kiro path gains no
    # call and no failure point in service of an adapter (harness-parity H13).
    if self.acp_backend in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION:
        handle._feed_advertised_model_cache()
        await handle._persist_advertised_models_if_changed()
    # Both halves of that snapshot are now known, which is what makes the
    # served-default check answerable: the model the backend picked for
    # this session can be one the account's partition does not serve.
    await handle.ensure_served_default()
    # Make a SESSION_CONFIG host actually ask, before anything can prompt it.
    # Wired HERE and not earlier because the call reads the option list
    # ``store_session_config`` just parsed: it has to know whether the option
    # was advertised to tell "not advertised" (INDETERMINATE) from "the write
    # was rejected" (BYPASSED). Self-gating on the routing table, so kiro-cli
    # and the KAS relay send nothing extra — they route through their agent
    # spec. An enforced host that cannot be routed refuses, and the refusal
    # travels the same cleanup path as a failed set_mode below: session/new
    # already succeeded, so a plain local unregister would leak the session in
    # the shared process.
    try:
        await handle.apply_session_permission_routing()
        if self.acp_backend in ACP_BACKENDS_APPROVE_FOR_ME:
            # Before any prompt: the session's approve-for-me reads ``on`` or ``off``.
            await kas_approve_for_me.settle(handle)
    except Exception:
        await self.terminate_session(session_id)
        raise
    self._guard_unresolved_mcp_refs(handle, ref_spec, active_agent, mcp_servers, mcp_json, scope)
    # How the session's stdio servers were launched, from the spec and array
    # already in hand: the watchdog's remote_flat scan finds the in-flight
    # tool's own server process by it. In-memory, so no scheduling point.
    handle.record_mcp_launches(ref_spec, mcp_servers)
    self._start_mount_check(handle, mcp_servers, session_id, session_key, request_sent_at)

    mode_switched = False
    staged_before_switch = 0
    set_mode_ran = False
    activated_alias: str | None = None
    # Set agent mode if specified. If set_mode raises, no handle is returned
    # to the caller, so terminate the session we just created above —
    # session/new already succeeded so the session exists in kiro-cli; a
    # plain local unregister would leak it in the shared process. terminate_
    # session also unregisters the queue. Mirrors the same cleanup in
    # load_session().
    #
    # Guard (A): only activate the mode when the backend advertised it in the
    # session/new `modes` list, or advertised no modes at all (older kiro-cli
    # / fake backend → attempt, backward-compatible). If modes ARE advertised
    # but the requested agent is absent, its ~/.kiro/agents/<agent>.json never
    # loaded (pre-spawn self-heal covers only the managed default). FAIL CLOSED
    # rather than silently leaving the session on kiro-cli's default mode: for
    # a restricted/app agent that would run a BROADER agent than requested (a
    # privilege escalation), so we terminate and raise an actionable error.
    #
    # Guard (A2) runs FIRST: the guard below never sees the agent `--agent`
    # selected, which on kiro-cli is every ordinary session's agent. See
    # _verify_spawn_agent_active.
    turn_timing.phase("session_register", (time.monotonic() - _t_register) * 1000.0)
    await self._verify_spawn_agent_active(session_id, resp, override=agent)
    # The agent to ACTIVATE. An explicit request always applies. When a KAS
    # custom agent was injected (``kas_agents`` non-empty) the runtime
    # default must be activated too: KAS has no --agent flag, so an injected
    # default that is not set here stays registered-but-inactive and the
    # session silently runs KAS's own default mode. On kiro ``kas_agents`` is
    # None and the --agent spawn already selected the default, so only an
    # explicit override reaches set_mode here.
    #
    # Asked of the routing table first (see _activates_agent_by_mode): a host
    # that governs its privileged tools some other way has no agent for
    # set_mode to resolve, so there is nothing to activate and nothing for
    # Guard (A) to fail closed on.
    mode_agent = (
        agent or (self._agent if kas_agents else None) if self._activates_agent_by_mode() else None
    )
    # Guard (C): the id may be advertised, yet as the HOST's own agent; a
    # set_mode would succeed and run that agent under the crewmate's name.
    # Asked of the harness as a seam (H13): the spawn-time hosts answer None
    # and the wire-registered one reads the stamp the engine put on the mode.
    # The id the host knows the agent by: a wire-registered batch went out under
    # kas_wire_agent_id (attach_kas_custom_agents), so the advertised modes and
    # set_mode name that; everything Crew records keeps the crewmate's own id.
    mode_wire = (
        kas_wire_agent_id(mode_agent)
        if mode_agent and kas_agents
        else self._wire_mode_id(mode_agent)
    )
    refusal = self._harness.activation_refusal(mode_wire, resp) if mode_wire else None
    if refusal:
        await self.terminate_session(session_id)
        raise AcpRuntimeError(refusal)
    if (
        mode_agent
        and mode_wire
        and (
            self._mode_available(mode_wire, resp)
            # The reader's framing hides an agent whose spec postdates the
            # adopted views; one fresh preparation tells that from a missing one.
            or await self._learn_unprojected_agent(
                mode_agent,
                aliases_before=(
                    _adopted_aliases(self) if views_before_request is None else views_before_request
                ),
            )
        )
    ):
        # Measured BEFORE the request goes out, which is the only moment the
        # answer is unambiguous: everything queued right now initialized
        # under the pre-switch mode. Reading it after set_mode returns would
        # count the switched-to agent's own registrations -- which kiro-cli
        # can emit before it answers -- as pre-switch, and those frames are
        # then consumed without being recorded, leaving the panel at a false
        # "no report" for the rest of the session.
        staged_before_switch = handle.queued_frame_count()
        reported_before_switch = handle.mcp_session_report().fold_mark()
        # Only the frame THIS activation sends may be judged afterwards.
        self._switched_model_record().pop(session_id, None)
        mode_t0 = time.monotonic()
        try:
            activated_alias = await self._activate_mode_bracketed(
                session_id,
                mode_agent,
                budget=budget,
                payload_snapshot=payload_snapshot,
                wire_registered=kas_agents is not None,
                mode_id=mode_wire,
            )
        finally:
            _add_start_phase(phases, "session_new.mode", mode_t0)
        turn_timing.phase("mode_switch", (time.monotonic() - mode_t0) * 1000.0)
        set_mode_ran = True
        handle.active_agent = mode_agent
        await self._served_default_after_mode(handle, session_id)
        # Whether set_mode actually SWITCHED modes: the servers that
        # initialized during session/new belong to the mode kiro-cli
        # started the session on. If the requested agent differs, those
        # staged registration frames describe the pre-switch roster and
        # must not arm the drain's idle shortcut while the switched-to
        # agent's own servers may still be booting. A start mode the host
        # registered without servers has no roster of its own to go stale
        # (start_mode_ran_servers), so its staged frames still count.
        _ids, _current, _adv = parse_session_modes(resp)
        mode_switched = (
            mode_wire != _current
            and (bool(_current) or self._harness.notification_aliases.mcp_readiness)
            and self._harness.start_mode_ran_servers(_current or "")
        )
        if mode_switched:
            # What reported before the switch was the previous agent's roster.
            handle.mcp_session_report().forget_reported(reported_before_switch)
    elif mode_agent:
        _ids, _current, _adv = parse_session_modes(resp)
        await self.terminate_session(session_id)
        known = await asyncio.to_thread(_known_mode_refusal, self, mode_agent, kas_agents)
        if known is not None:
            cause, remedy = known
        else:
            cause, remedy = await asyncio.to_thread(
                unavailable_mode_explanation,
                mode_agent,
                kiro_cli_engine=self._harness.backend == ACP_BACKEND_KIRO,
            )
        raise AcpRuntimeError(
            f"Agent mode {mode_agent!r} is not available on this session "
            f"(advertised modes: {_ids or 'none'}); {cause} Refusing to run "
            f"the backend default mode {_current or '(unknown)'} in its place. "
            f"{remedy}"
        )

    # Drain MCP-server-init / oauth / config notifications before the first
    # prompt so they don't race into the first turn (parity with
    # AcpClient._drain_notifications). Best-effort, bounded: exits shortly
    # after the servers report, or at the no-report ceiling if none do.
    # A runtime declared MCP-free skips the ceiling — nothing can arm it.
    # After a real mode SWITCH, reports staged during session/new describe
    # the pre-switch roster, so they must not arm the idle shortcut.
    # The caller's early writes go out first, so the engine answers them while
    # this wait runs instead of after it (``on_mode_set``).
    drain_done: asyncio.Event | None = None
    if on_mode_set is not None:
        drain_done = asyncio.Event()
        # Only the tasks ``on_mode_set`` starts copy the event: a write the wait
        # below sends itself keeps its own bound.
        context_token = START_WAIT_END.set(drain_done)
        try:
            on_mode_set(handle)
        finally:
            START_WAIT_END.reset(context_token)
    mcp_t0 = time.monotonic()
    try:
        if self._harness.notification_aliases.mcp_readiness:
            readiness_params: dict[str, Any] = {"mcpServers": mcp_servers}
            attach_kas_custom_agents(readiness_params, kas_agents)
            _t_mcp = time.monotonic()
            await self._wait_managed_mcp(
                handle,
                readiness_params,
                active_agent,
                budget,
                staged_before_switch if mode_switched else 0,
                start_priority,
            )
            turn_timing.phase("mcp_wait", (time.monotonic() - _t_mcp) * 1000.0)
        elif self._expect_mcp_reports and self._host_sends_mcp_init:
            await handle.drain_init(
                stale_report_frames=staged_before_switch if mode_switched else 0
            )
            from kiro_crew.acp.crew_servers_wait import wait_crew_servers  # call-time: facade

            await wait_crew_servers(handle)
        else:
            await handle.drain_init(no_report_ceiling=0.0)
    finally:
        _add_start_phase(phases, "session_new.mcp_ready", mcp_t0)
        if drain_done is not None:
            drain_done.set()
    # The start has read every frame it counts: the queue now waits for a turn.
    # No turn can be running yet, since the handle has not been handed out.
    set_parked(self._session_queues.get(session_id), True)

    if active_agent == self._agent and str(session_work_dir) == str(self._work_dir):
        self._copy_native_launch_sources(
            handle, set_mode_ran=set_mode_ran, activated_alias=activated_alias
        )
    handle.native_context_documents.update(projected_sources)
    # Inline prompt bytes and file resources come from the same activated
    # wire definition. Conditional and indexed resources remain native. Only a
    # KAS known to apply a custom agent's prompt holds it; an old one drops it.
    for definition in kas_agents or ():
        if (
            definition.get("id") == active_agent
            and isinstance(definition.get("prompt"), str)
            and handle.kas_agent_prompt_applied
        ):
            handle.native_context_documents[f"template://{active_agent}#prompt"] = definition[
                "prompt"
            ]
            session_head.record(handle.native_context_documents, active_agent, definition["prompt"])

    # Each session start forks another agent process under the root, and
    # its MCP servers have just reported, so scan again: the spawn snapshot
    # predates all of them. The pass runs beside the session rather than in
    # front of the first prompt; every kill waits for it, so nothing signals
    # by a record it has not written (_record_tree_in_background).
    #
    # Startup is over by this point: session/new has succeeded, which is the
    # proof no sandbox refusal on the way here was fatal. So the startup latch
    # is spent, and spending it -- rather than merely ceasing to arm it -- is
    # what makes every consumer correct by construction: a translator reached
    # after this can only ever see False, so none of them re-derives the window.
    #
    # First session only. A later session/new on a warm runtime is ordinary
    # mid-life work, and a refusal its child prints then says nothing about
    # whether the agent process can start.
    self._first_session_ready = True
    self._saw_sandbox_init_failure = False
    self._saw_delegate_launch_failure = False
    self._saw_kas_engine_refusal = False
    self._record_tree_in_background()

    if prereg_clients:
        # After the queue exists, so the status frames the engine's reconnect sends
        # reach this session's report, and before the claim below, so a failure or a
        # cancellation in the wait still tears the session down.
        await kas_client_secret.deliver_prereg_clients(self, session_id, prereg_clients)

    self._unclaimed_new_sessions.discard(session_id)
    logger.info("Created session %s on runtime PID %d", session_id, self._pid or 0)
    return handle


def _known_mode_refusal(
    runtime: AcpRuntime, agent: str, kas_agents: list[dict[str, Any]] | None
) -> tuple[str, str] | None:
    """``(cause, remedy)`` when Kiro Crew itself knows why *agent* is not a mode, else ``None``.

    Two causes are known without reading the agent file again:

    * Crew sent *agent*'s definition with this session (KAS), so the engine did
      not read any file. It leaves out a definition its schema rejects, and says
      nothing about which field.
    * The kiro-cli skill view refused the agent (``NativeSkillProjection.errors``),
      for example because it maps skills and withholds ``skill_search``. That
      sentence is the reason, and the file itself parses.

    ``None`` sends the caller to :func:`unavailable_mode_explanation`. Blocking
    (the KAS-offered read): run it off the event loop.
    """
    if kas_agents and any(isinstance(a, dict) and a.get("id") == agent for a in kas_agents):
        return (
            "Kiro Crew sent its definition with this session, but the engine did not "
            "register it: the engine leaves out a definition whose fields do not match "
            "its agent format, without naming the field.",
            "Check that each field of the agent file has the type the agent format "
            "documents (for example, excludedTools is a list of names), then start a "
            "new session.",
        )
    projection = getattr(runtime, "_native_skill_projection", None)
    errors = getattr(projection, "errors", None)
    if projection is None or not isinstance(errors, dict) or agent not in errors:
        return None
    try:
        projection.agent(agent)
    except ValueError as exc:
        return (
            f"Kiro Crew's skill view refused it: {exc}.",
            (
                "Drop the agent's skill:// resources, or spawn it with backend 'kas'."
                if kas_offered()
                else "Drop the agent's skill:// resources."
            ),
        )
    return None


async def _close_late_probe(runtime: AcpRuntime, answer: asyncio.Future[Any]) -> None:
    """Tear down the session a timed-out entitlement probe's ``session/new`` created.

    The late answer reaches only this: no handle, collector or record holds the
    probe's id, so without it the session stays in the shared process. The id is
    checked here, with no await before the teardown, so a session registered after
    the answer landed is never closed.
    """
    if answer.cancelled() or answer.exception() is not None:
        return  # no answer, or the host refused: no session was created
    resp = answer.result()
    session_id = str(resp.get("sessionId") or "") if isinstance(resp, dict) else ""
    if session_id and session_id not in runtime._session_queues:
        await runtime._teardown_late_session(session_id)


async def probe_advertised_models(
    self: AcpRuntime, *, force: bool = False, not_before: float = 0.0
) -> list[dict[str, str]]:
    """Fetch a fresh advertised-model (entitlement) snapshot from this backend.

    A session's ``availableModels`` is captured once, from its own
    ``session/new`` response, and the backend resolves that answer from the
    account state it holds at that instant — a lookup racing a token refresh
    or a cold start can answer with the default (free-tier) set. A long-lived
    session holding such an answer refuses models the account actually has,
    and nothing ever corrects it. This re-asks the question on the SAME live
    process with a throwaway minimal session (only project-server refusal stubs,
    no mode activation), terminated before returning, or, when its ``session/new``
    outlives the probe's budget, once the late answer lands.

    Single-flight + short TTL, on TWO clocks. A non-empty SUCCESS is replayed
    for :data:`_ENTITLEMENT_PROBE_TTL_SECS` (its result clock); an empty or
    FAILED attempt replays as ``[]`` (no evidence) for the same window (its
    attempt clock) without re-opening a session, so a burst of failures on
    the picker read path costs one round-trip. A failure never revives an
    expired success — the two clocks are independent.

    ``force=True`` skips ONLY the attempt-clock replay: a USER ACTION (an
    explicit ``set_model`` pick, the spawn-time pin withhold) must earn a
    fresh probe rather than be refused on a recent no-evidence failure: an
    explicit action always earns a real answer. It still honours the
    result-clock replay of a recent non-empty success (fresh evidence —
    nothing is gained by re-probing) and still serializes on the
    single-flight lock. The picker read path leaves ``force=False`` so it
    keeps the burst cap.

    ``not_before`` is a freshness floor on the result-clock replay: a caller
    passes the monotonic time of the snapshot it already holds, and a replay
    never answers with a result older than that snapshot. The shared result
    cache spans every session on this process, so without the floor a broad
    answer cached before an entitlement downgrade would overwrite a newer
    session's correctly narrower ``session/new`` snapshot. A cached result
    older than the floor is not evidence for that caller: the attempt-clock
    logic below decides between ``[]`` and a fresh probe, whose result is
    always newer than the floor.

    Returns the normalized advertised list, or ``[]`` when the probe fails
    or advertises nothing. An empty return is NOT evidence about
    entitlement — callers must keep whatever snapshot they already hold.
    """
    async with self._entitlement_probe_lock:
        now = time.monotonic()
        # Two-clock guard so a failure never extends the life of an old
        # success. If the last SUCCESSFUL result is still within TTL, replay
        # it (even under force: a fresh success is fresh evidence). Otherwise,
        # if the last ATTEMPT of any outcome (incl. a failure that re-stamped
        # only the attempt clock) is within TTL, return [] — no evidence, fail
        # open — WITHOUT opening a fresh session/new, UNLESS force=True, which
        # a user action passes to earn a fresh probe rather than be refused on
        # a recent no-evidence failure. Only past both windows (or forced past
        # the attempt window) do we probe again. Both clocks are 0.0 until the
        # first completed attempt, so neither branch fires before one. Both
        # replays also require their clock to be at least as new as the
        # caller's own snapshot (``not_before``): a cached answer never
        # replaces a newer one, and a failed attempt that predates the
        # caller's snapshot never stands in for the probe that snapshot has
        # yet to receive.
        if (
            self._entitlement_probe_result
            and self._entitlement_probe_result_at > 0.0
            and self._entitlement_probe_result_at >= not_before
            and now - self._entitlement_probe_result_at < _ENTITLEMENT_PROBE_TTL_SECS
        ):
            return list(self._entitlement_probe_result)
        if (
            not force
            and self._entitlement_probe_attempt_at > 0.0
            and self._entitlement_probe_attempt_at >= not_before
            and now - self._entitlement_probe_attempt_at < _ENTITLEMENT_PROBE_TTL_SECS
        ):
            return []
        if not self._initialized or self._dead or self._process is None:
            return []
        from kiro_crew.agent_sdk.project_mcp_holds import hold_session_params

        session_id = ""
        self._session_inits_in_flight += 1
        try:
            try:
                params = await hold_session_params(
                    self.acp_backend,
                    self._agent,
                    build_session_new_params(await self._session_work_dir(), mcp_servers=[]),
                    agent_version=self._agent_version,
                )
                resp = await self._send_and_await(
                    METHOD_SESSION_NEW, params, timeout=_ENTITLEMENT_PROBE_TIMEOUT
                )
                session_id = str(resp.get("sessionId") or "")
            finally:
                # Close the init scope even on failure so staged init
                # notifications from this probe never leak into a later
                # real session's queue.
                self._finish_session_init(session_id)
        except Exception as exc:
            logger.debug("entitlement probe session/new failed", exc_info=True)
            # A session/new that outlived the probe's budget stays registered
            # (``adopted_future``) and may still answer with a session the host
            # created; nobody else owns it, so it is torn down when it lands.
            adopted = getattr(exc, "adopted_future", None)
            if isinstance(adopted, asyncio.Future):

                def _on_late(done: asyncio.Future[Any]) -> None:
                    task = asyncio.ensure_future(_close_late_probe(self, done))
                    _ABANDONED_NEW_CLOSES.add(task)
                    task.add_done_callback(_ABANDONED_NEW_CLOSES.discard)

                adopted.add_done_callback(_on_late)
            # Stamp the ATTEMPT clock only (never the result clock), so a
            # burst of failing reads costs one session/new within the TTL
            # while the last SUCCESSFUL result keeps expiring on its own
            # clock — a failure can never revive a stale success.
            self._entitlement_probe_attempt_at = time.monotonic()
            return []
        # The answer's freshness is the moment it ARRIVED, stamped before the
        # teardown below. Stamping after the terminate round-trip would date
        # the answer later than a real session/new that completed during
        # that await, and the freshness floor would then let this older
        # answer replay over that session's newer snapshot.
        completed_at = time.monotonic()
        try:
            # Reads BOTH shapes, through the same fold the session-init capture
            # uses. Reading only ``models`` answers [] for a host whose list is a
            # ``configOptions`` select, and [] is contractually "no evidence" --
            # so the degraded snapshot this probe exists to correct would be the
            # one thing it could never correct.
            fresh = advertised_models_from_session(resp, self.acp_backend)
        finally:
            if session_id:
                # Evict the probe session from the shared process; never
                # raises (best-effort by contract). Nothing records the probe's
                # id, so it is freed on the backend even where teardown is local.
                self._unclaimed_new_sessions.add(session_id)
                await self.terminate_session(session_id)
        # A non-empty answer updates the stored result and its OWN clock, so
        # it is replayed until that clock expires. An empty answer leaves the
        # stored result (and its clock) untouched — no evidence, fail open.
        if fresh:
            self._entitlement_probe_result = list(fresh)
            self._entitlement_probe_result_at = completed_at
        # The attempt clock is stamped on EVERY completed probe, empty
        # included, so a burst of reads within the TTL costs one session/new
        # whether or not the backend advertised anything.
        self._entitlement_probe_attempt_at = completed_at
        return fresh
