"""Session-start admission for the shared ACP runtime.

Owns the gateway-wide cold-start admission every runtime spawn enters, the
``SessionStartGate`` that bounds concurrent ``session/new`` requests per event loop,
and the ``StartCollector`` that keeps a timed-out ``session/new`` alive until its late
answer is adopted, torn down or abandoned, with the start timeouts they read.
``AcpRuntime`` drives all of them.

``kiro_crew.acp.runtime`` re-exports every name defined here.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections import deque
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.config import live
from kiro_crew.session_start_sizing import (
    AUTO,
    cached_session_start_concurrency,
    effective_session_start_concurrency,
    is_auto,
)
from kiro_crew.start_priority import PrioritySemaphore, StartPriority

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

# The functions read ``time``, ``weakref``, ``AcpSessionHandle`` and ``AcpRuntimeDead``
# through ``kiro_crew.acp.runtime``, imported inside the function: a test that replaces
# one of those bindings there -- most often with a clock it steps -- reaches this code
# at call time, as it did when the code lived there. The ``weakref`` bound here builds
# the two registries below once, at import. Circular import: ``kiro_crew.acp.runtime``
# imports this module while it loads, so this code cannot import it at the top.

# Logged under the runtime's name: start admission is the runtime's, and operator log
# filters and level settings key on that name.
logger = logging.getLogger("kiro_crew.acp.runtime")


# One gateway event loop owns many independent SessionManager and worker-pool
# callers. Keep their expensive subprocess spawn + initialize handshakes behind
# one low process-wide-per-loop bound; worker pools use the same default.
_COLD_START_MAX_CONCURRENT = 2


def _refuse_without_containment() -> None:
    """Fail closed when Shared Crew's hard-limit mode finds containment missing.

    The backstop under every runtime spawn and ``session/new``, including entry
    points that never reach the fair admission gate: with
    ``dashboard.shared_crew.hard_limits`` on and the last containment probe
    refusing, no runtime starts. An in-memory read; with the mode off, or no
    probe yet, it does nothing.
    """
    try:
        from kiro_crew.shared_crew.containment import ContainmentUnavailable, hard_mode_refusal
    except Exception:  # pragma: no cover - import failure never blocks a start
        return
    reason = hard_mode_refusal()
    if reason is not None:
        raise ContainmentUnavailable(reason)


class _ColdStartAdmission:
    """Loop-affine admission state for runtime spawn + initialize.

    A :class:`PrioritySemaphore` (rule: ``kiro_crew.start_priority``).
    """

    def __init__(self, limit: int) -> None:
        self.semaphore = PrioritySemaphore(limit)

    @property
    def active(self) -> int:
        """Spawns holding admission (the semaphore's own count)."""
        return self.semaphore.held_count

    @property
    def queued(self) -> int:
        """Spawns waiting for admission (the semaphore's own count)."""
        return self.semaphore.queued

    async def acquire(self, priority: StartPriority) -> float:
        from kiro_crew.acp.runtime import time

        _refuse_without_containment()
        started = time.monotonic()
        await self.semaphore.acquire(priority)
        return (time.monotonic() - started) * 1000.0

    def release(self, priority: StartPriority) -> None:
        # No default: a release must name the priority its acquire took, and a
        # defaulted one would mis-count silently while that class holds a permit.
        self.semaphore.release(priority)


# asyncio synchronization primitives are loop-affine. Gateways normally have one
# loop, while tests and embedded callers can create several; keying by loop keeps
# the production bound gateway-wide without binding a semaphore to the wrong loop.
_cold_start_admissions: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.ReferenceType[_ColdStartAdmission]
] = weakref.WeakKeyDictionary()
_cold_start_admissions_lock = threading.Lock()


def _cold_start_admission() -> _ColdStartAdmission:
    """The current loop's admission, at the configured width.

    The width is ``agent.runtime_spawn_concurrency`` as the process's session
    manager published it (``cold_start_sizing.configured_runtime_spawn_width``),
    else :data:`_COLD_START_MAX_CONCURRENT` for a caller that built none. The
    published width grows once the gateway's post-bind host reading lands and
    moves either way when the setting changes, so every lookup resizes an
    existing admission to it (an int compare; ``PrioritySemaphore.resize``, so a
    narrower one cancels no spawn already in). A spawn that ran before the
    manager published is therefore not stuck at the default for the loop's
    lifetime.
    """
    from kiro_crew.acp.runtime import weakref
    from kiro_crew.cold_start_sizing import configured_runtime_spawn_width

    loop = asyncio.get_running_loop()
    published = configured_runtime_spawn_width()
    width = _COLD_START_MAX_CONCURRENT if published is None else published
    with _cold_start_admissions_lock:
        admission_ref = _cold_start_admissions.get(loop)
        admission = admission_ref() if admission_ref is not None else None
        if admission is None:
            admission = _ColdStartAdmission(width)
            _cold_start_admissions[loop] = weakref.ref(admission)
        elif published is not None and width != admission.semaphore.limit:
            admission.semaphore.resize(width)
        return admission


def _cold_start_counts() -> tuple[int, int]:
    """Current-loop active and queued starts for bounded diagnostics."""
    admission = _cold_start_admission()
    return admission.active, admission.queued


# ── Session-start gate (RFC §4.4) ─────────────────────────────────────────────
#
# ``_ColdStartAdmission`` above bounds runtime spawn + initialize. This bounds
# the OTHER expensive start: ``session/new`` on an already-running runtime,
# which blocks while kiro-cli initializes the session's MCP servers. Under a
# burst of subagent starts every session/new competes for the same process,
# each one gets slower, and the 90s budget is hit by requests that would have
# completed in isolation -- a timeout that says nothing about the runtime's
# health. The gate keeps at most ``agent.session_start_concurrency`` (default
# ``auto``: sized once per process from the host by ``session_start_sizing``)
# session/new requests outstanding per event loop; waiters are ordered by
# ``StartPriority`` (rule: ``kiro_crew.start_priority``).
# It never narrows on purpose: the adaptive loop lives in the gatewayd spawn
# gate and the execution-cap controller, and two loops adapting one resource
# both ways oscillate. An ``auto`` gate only widens, when the host reading's
# memory figure rises after boot. The same gate serves every harness (kiro-cli, KAS, a
# later Claude host): it wraps ``create_session``, which every backend's
# session start runs through.
_SESSION_START_CONCURRENCY_DEFAULT = 2
_SESSION_START_CONCURRENCY_FLOOR = 1

# How many of the gate's permits are RESERVED for a ``session/new`` that has not
# gone out yet, expressed as a shortfall from the limit: a
# :class:`StartCollector` may hold at most ``limit - this`` permits.
#
# Without the reservation the gate starves. A timed-out start does not release
# its permit -- it hands it to a collector that keeps it for
# ``agent.start_collect_timeout_secs`` (default 300 s) -- so at the default
# limit of 2, two slow starts park BOTH permits for five minutes and every
# session/new on the whole gateway queues behind them, including the retries
# those failures produce, whose own timeouts create more collectors. Observed on
# an operator host: one member slot spent 15 consecutive auto-nudge cycles on
# ``session/new timed out after 90s (0/10 MCP server(s) reported)`` while no new
# agent process was ever spawned -- every attempt was waiting in this queue.
#
# Reserving one permit bounds what the collecting population can claim instead
# of letting it become the whole gate. A collector denied the hand-off still
# runs and still owns its request (the session it may yet receive is still
# adopted or torn down); it simply does not hold back-pressure it cannot
# release. At ``limit == 1`` the ceiling is 0, so no collector holds a permit --
# which is the only reading of "always keep one free" that a single-permit gate
# admits.
_COLLECTOR_PERMIT_HEADROOM = 1


def _resolve_session_start_concurrency() -> int:
    """Snapshot ``agent.session_start_concurrency`` from config (off-loop caller)."""
    try:
        from kiro_crew.config import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        return max(
            _SESSION_START_CONCURRENCY_FLOOR,
            effective_session_start_concurrency(cfg.agent.session_start_concurrency),
        )
    except Exception:
        logger.debug("session_start_concurrency unreadable -- using default", exc_info=True)
        return _SESSION_START_CONCURRENCY_DEFAULT


def _record_session_start(start_t0: float, *, ok: bool, attributable_timeout: bool = False) -> int:
    """Feed one ``session/new`` outcome to the adaptive controller, when one runs.

    The controller is process-wide (``adaptive.controller.current``); without
    one this is a no-op. ``key`` groups the samples by the start kind so a slow
    ACP handshake reads apart from a slow MCP backend spawn. Returns the
    controller's id for the sample, or 0 when none was recorded.
    """
    from kiro_crew.acp.runtime import time

    try:
        from kiro_crew.adaptive.controller import current as _current_controller

        controller = _current_controller()
        if controller is None:
            return 0
        sample_id = controller.record_start(
            (time.monotonic() - start_t0) * 1000.0,
            ok=ok,
            attributable_timeout=attributable_timeout,
            key="acp:session/new",
        )
        return sample_id if isinstance(sample_id, int) else 0
    except Exception:
        logger.debug("session start sample not recorded", exc_info=True)
        return 0


class SessionStartGate:
    """Loop-affine :class:`PrioritySemaphore` around ``session/new``.

    Ordered by :class:`StartPriority` (rule: ``kiro_crew.start_priority``); no
    foreground reserve, so the width and the collector headroom are as configured.

    ``acquire()`` returns a :class:`StartPermit` carrying the queue wait in
    milliseconds so the caller can set the run's start clock at gate EXIT --
    time spent waiting here is queue time and must not count against the
    session-start budget or the startup watchdog. ``StartPermit.release()`` is
    idempotent, which is what makes "released exactly once on every path"
    checkable: ``releases`` counts real releases.
    """

    def __init__(self, limit: int, *, auto: bool = False, configured: object = None) -> None:
        self.limit = max(_SESSION_START_CONCURRENCY_FLOOR, int(limit))
        # Whether the setting this gate is sized from is ``auto``, and that
        # setting as read. ``configured`` is ``None`` for a gate built without
        # one (the ``_bg`` gate, a test's): such a gate never follows the setting.
        self.auto = auto
        self.configured = configured
        self.semaphore = PrioritySemaphore(self.limit)
        self.releases = 0
        # Permits currently held by a StartCollector rather than by a live
        # ``session/new``. Bounded by ``collector_hold_ceiling`` so a fresh start
        # always has somewhere to go -- see _COLLECTOR_PERMIT_HEADROOM.
        self.collector_holds = 0

    @property
    def active(self) -> int:
        """Starts holding a permit, collector-held ones included."""
        return self.semaphore.held_count

    @property
    def queued(self) -> int:
        """Starts waiting for a permit (the semaphore's own count)."""
        return self.semaphore.queued

    @property
    def collector_hold_ceiling(self) -> int:
        """How many permits :class:`StartCollector` instances may hold at once."""
        return max(0, self.limit - _COLLECTOR_PERMIT_HEADROOM)

    def widen_to(self, limit: int) -> None:
        """Grow to *limit* permits; never shrinks.

        Held permits stay held and queued starts are handed the new ones
        (``PrioritySemaphore.widen_to``); the collector ceiling follows the limit.
        Call on the loop that owns the gate.
        """
        if limit > self.limit:
            self.resize(limit)

    def resize(self, limit: int) -> None:
        """Make *limit* the gate's width, wider or narrower.

        ``PrioritySemaphore.resize``: a narrower gate admits no new start until
        fewer than *limit* hold a permit, and no start is cancelled. The
        collector ceiling follows the limit; a collector already holding past a
        lower ceiling keeps its permit until it lets go. Call on the loop that
        owns the gate.
        """
        self.limit = max(_SESSION_START_CONCURRENCY_FLOOR, int(limit))
        self.semaphore.resize(self.limit)

    async def acquire(self, priority: StartPriority = StartPriority.BACKGROUND) -> "StartPermit":
        from kiro_crew.acp.runtime import time

        _refuse_without_containment()
        started = time.monotonic()
        await self.semaphore.acquire(priority)
        return StartPermit(self, (time.monotonic() - started) * 1000.0, priority)

    def _reserve_collector_hold(self) -> bool:
        """Claim one collector hold, or refuse when the ceiling is reached."""
        if self.collector_holds >= self.collector_hold_ceiling:
            return False
        self.collector_holds += 1
        return True

    def _release(self, priority: StartPriority, *, collector_held: bool = False) -> None:
        if collector_held:
            self.collector_holds = max(0, self.collector_holds - 1)
        self.releases += 1
        self.semaphore.release(priority)


class StartPermit:
    """One acquired gate slot; ``release()`` is a no-op after the first call."""

    def __init__(
        self, gate: SessionStartGate, queue_wait_ms: float, priority: StartPriority
    ) -> None:
        self._gate = gate
        self.queue_wait_ms = queue_wait_ms
        self.priority = priority
        self.released = False
        # True once a StartCollector owns this permit for the rest of its life,
        # which is what the gate counts against ``collector_hold_ceiling``.
        self.collector_held = False

    def gate_state(self) -> str:
        """The gate's queue state, for a log line (``PrioritySemaphore.describe``)."""
        return self._gate.semaphore.describe()

    def gate_counts(self) -> tuple[int, int]:
        """``(active, queued)`` for the gate this permit came from."""
        return (self._gate.active, self._gate.queued)

    def hold_for_collector(self) -> bool:
        """Let a :class:`StartCollector` keep this permit, if the gate allows it.

        False when the permit is already released or already collector-held, or
        when collectors hold the gate's whole collector budget. The caller then
        releases the permit itself and gives the collector none: the collector is
        still created and still owns its request, but a start that has not gone
        out yet is never made to queue behind one that already gave up.
        """
        if self.released or self.collector_held:
            return False
        if not self._gate._reserve_collector_hold():
            return False
        self.collector_held = True
        return True

    def release(self) -> bool:
        if self.released:
            return False
        self.released = True
        self._gate._release(self.priority, collector_held=self.collector_held)
        return True


_session_start_gates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, SessionStartGate] = (
    weakref.WeakKeyDictionary()
)
_session_start_gates_lock = threading.Lock()


#: ``SessionStartGate.configured`` of a gate sized while the live snapshot was not
#: armed: it takes the setting from the first armed lookup on.
_SIZED_BEFORE_THE_SNAPSHOT = object()


def _follow_live_setting(gate: SessionStartGate) -> None:
    """Resize *gate* when the armed live snapshot's setting differs from its own.

    No I/O: an explicit integer is used as is, and ``auto`` is sized from the
    cached host reading (``cached_session_start_concurrency``), the reading
    :func:`_widen_auto_gate` then keeps following. A gate built without a
    setting (``configured`` is ``None``), or a snapshot that is not armed or not
    readable, changes nothing.
    """
    if gate.configured is None:
        return
    agent = live.section_in_force("agent", None)
    if agent is None:
        return
    try:
        raw = agent.session_start_concurrency
    except Exception:
        return
    if raw == gate.configured and type(raw) is type(gate.configured):
        return
    if is_auto(raw):
        gate.auto, gate.configured = True, raw
        gate.resize(cached_session_start_concurrency(AUTO))
    elif isinstance(raw, int) and not isinstance(raw, bool):
        gate.auto, gate.configured = False, raw
        gate.resize(raw)


def _widen_auto_gate(gate: SessionStartGate) -> None:
    """Grow an ``auto`` *gate* to the width the cached host reading gives now.

    That reading's memory figure can rise after boot
    (``session_start_sizing.refresh_host_capacity``), so a gate built while
    memory was short is not held at that width. Never shrinks. Decided by the
    gate's mode (``SessionStartGate.auto``), which :func:`_follow_live_setting`
    keeps in step with the setting, so a gate on an explicit integer is left
    alone. No I/O: the cached reading only.
    """
    if gate.auto:
        gate.widen_to(cached_session_start_concurrency(AUTO))


#: ``session/new`` requests one runtime process answers at once under ``auto``.
#: The gate was one per event loop, sized for a start that was a process tree of
#: its own (3 GB, 4 cores: ``session_start_sizing``); with chat processes shared,
#: most starts are a join to a running process, and one loop-wide gate of 8 made
#: every process's starts wait for every other's. A KAS engine answers on one
#: node thread, so the bound that protects it is per process.
PER_RUNTIME_SESSION_STARTS = 8

_runtime_session_start_gates: weakref.WeakKeyDictionary[object, SessionStartGate] = (
    weakref.WeakKeyDictionary()
)


def runtime_session_start_gate(runtime: object) -> SessionStartGate:
    """*runtime*'s own ``session/new`` gate, made the first time it is asked for.

    ``auto`` (the default) gives each runtime :data:`PER_RUNTIME_SESSION_STARTS`;
    an explicit ``agent.session_start_concurrency`` is that many per runtime. Used
    only with the runtime fabric on (``runtime_session_create``); off, the loop's
    one gate (:func:`session_start_gate`) keeps main's per-process meaning. Read from the armed live snapshot
    only (no I/O): before one exists the ``auto`` width applies, and each later lookup
    resizes the gate to the setting (``SessionStartGate.resize``). Keyed weakly by
    the runtime object, so a gate lives exactly as long as its process's runtime.
    """
    with _session_start_gates_lock:
        gate = _runtime_session_start_gates.get(runtime)
        if gate is None:
            gate = SessionStartGate(_per_runtime_width())
            _runtime_session_start_gates[runtime] = gate
    if gate.limit != (width := _per_runtime_width(gate.limit)):
        gate.resize(width)
    return gate


def _per_runtime_width(unread: int = PER_RUNTIME_SESSION_STARTS) -> int:
    """The setting's width per runtime; *unread* while the live snapshot gives none."""
    try:
        agent = live.section_in_force("agent", None)
        if agent is None:
            return unread
        raw = agent.session_start_concurrency
        return PER_RUNTIME_SESSION_STARTS if is_auto(raw) else max(1, int(raw))
    except Exception:
        return unread


async def session_start_gate() -> SessionStartGate:
    """The current loop's gate, sized from config the first time it is asked for.

    The ``session/new`` gate with the runtime fabric off; with it on,
    :func:`runtime_session_start_gate` is, and this one still sizes the sub-agent
    in-startup cap's diagnostics and tests.

    Config is resolved off-loop (``KiroCrewConfig.load`` is disk I/O) unless the
    live watcher's snapshot is armed. Each later lookup follows the setting as
    the armed snapshot reads it (:func:`_follow_live_setting`), so a saved change
    resizes the gate in place; an ``auto`` gate is also widened to what the
    cached host reading gives now (:func:`_widen_auto_gate`). The gate is a
    strong value keyed weakly by loop, so it lives exactly as long as its loop.
    """
    loop = asyncio.get_running_loop()
    with _session_start_gates_lock:
        gate = _session_start_gates.get(loop)
    if gate is not None:
        _follow_live_setting(gate)
        _widen_auto_gate(gate)
        return gate
    agent = live.section_in_force("agent", None)
    limit: int | None = None
    # Only a gate the armed snapshot says is ``auto`` widens on a host reading;
    # one built with no snapshot keeps the width it resolves here until the
    # snapshot arms.
    auto = False
    configured: object = _SIZED_BEFORE_THE_SNAPSHOT
    if agent is not None:
        # An explicit integer is used as is; "auto" needs the host probe (disk
        # I/O), so it falls through to the off-loop resolver below.
        try:
            raw = agent.session_start_concurrency
            auto = is_auto(raw)
            configured = raw
            limit = None if isinstance(raw, str) else int(raw)
        except Exception:
            limit = None
    if limit is None:
        limit = await asyncio.to_thread(_resolve_session_start_concurrency)
    with _session_start_gates_lock:
        gate = _session_start_gates.get(loop)
        if gate is None:
            gate = SessionStartGate(limit, auto=auto, configured=configured)
            _session_start_gates[loop] = gate
    return gate


# ── Session-start gate for the shared ``_bg`` runtime ─────────────────────────
#
# Every ``run_bg_oneliner`` (auto-titles, nav labels, folder icons, summaries,
# STT endpointing) opens a fresh ``session/new`` on the one shared ``_bg``
# runtime, and that one process answers them serially (~0.9 s each). On the gate
# above they cost people their starts even with start priority: a title fires on
# the first send, so in a burst the titles reach the gate seconds before the
# senders' own starts have finished spawning and take the permits first, and each
# one holds its permit for as long as it waits inside the ``_bg`` process. So
# ``_bg`` starts take this gate instead and never hold or queue for a user permit.
# One permit, because the process serializes them anyway; ordered by start
# priority like the user gate, so a FOREGROUND one-liner goes ahead of queued
# titles. Fixed, not configured: it bounds no resource the operator sizes. At one
# permit ``collector_hold_ceiling`` is 0, so a timed-out ``_bg`` start never
# parks the only permit in a collector.
_BG_RUNTIME_SESSION_START_CONCURRENCY = 1

_bg_runtime_session_start_gates: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, SessionStartGate
] = weakref.WeakKeyDictionary()


async def bg_runtime_session_start_gate() -> SessionStartGate:
    """The current loop's gate for ``session/new`` on the shared ``_bg`` runtime."""
    loop = asyncio.get_running_loop()
    with _session_start_gates_lock:
        gate = _bg_runtime_session_start_gates.get(loop)
        if gate is None:
            gate = SessionStartGate(_BG_RUNTIME_SESSION_START_CONCURRENCY)
            _bg_runtime_session_start_gates[loop] = gate
    return gate


# Bounds every init-frame holder: ``_split_init_frames`` and ``StartCollector`` below,
# and ``AcpRuntime``'s staging deque. A frame is staged only while the session
# id that would claim it is still unknown, so one that nobody ever claims must
# not accumulate for the runtime's life.
_INIT_NOTIFICATION_BUFFER_LIMIT = 100


def _split_init_frames(
    staged: "deque[JsonRpcMessage]", session_id: str
) -> tuple[list[JsonRpcMessage], "deque[JsonRpcMessage]"]:
    """Partition staged init frames into *session_id*'s and everyone else's.

    An empty *session_id* claims NOTHING: a start whose request never answered
    has no id to match on, and matching everything there would hand it a
    concurrent start's registrations.
    """
    matched: list[JsonRpcMessage] = []
    retained: deque[JsonRpcMessage] = deque(maxlen=_INIT_NOTIFICATION_BUFFER_LIMIT)
    for msg in staged:
        params = msg.params if isinstance(msg.params, dict) else {}
        if session_id and str(params.get("sessionId") or "") == session_id:
            matched.append(msg)
        else:
            retained.append(msg)
    return matched, retained


StartAdopter = Callable[[str, dict[str, Any]], Awaitable[bool]]

START_OUTCOME_ADOPTED = "adopted"
START_OUTCOME_TORN_DOWN = "torn_down"
START_OUTCOME_ABANDONED = "abandoned"
START_OUTCOME_RUNTIME_DEAD = "runtime_dead"
START_OUTCOME_ERROR = "error"


class StartCollector:
    """Owns a ``session/new`` whose answer outlived the caller's budget.

    Created by :meth:`AcpRuntime.create_session` on timeout. Holds the adopted
    request future and the gate permit, and waits up to ``timeout``
    (``agent.start_collect_timeout_secs``) for the answer:

    * late result + an adopter registered -> the adopter decides; ``True``
      means the session continues under its original owner (``adopted``);
    * late result, no adopter (or the adopter declined) -> the session is torn
      down through the runtime's normal per-session teardown (``torn_down``),
      never by killing the shared runtime;
    * the runtime dies -> nothing to tear down (``runtime_dead``);
    * the cleanup deadline passes -> the request is dropped (``abandoned``).

    Whichever path settles it releases the gate permit exactly once and
    unregisters the collector. ``settled`` is an ``asyncio.Event`` for callers
    that want to wait for the verdict.

    It also holds the MCP-init frames its session may still send, because those
    frames name a session id nobody can claim until this request answers -- see
    :meth:`stage_init_frame`.
    """

    def __init__(
        self,
        runtime: "AcpRuntime",
        req_id: int,
        future: "asyncio.Future[dict[str, Any]]",
        *,
        permit: "StartPermit | None",
        timeout: float,
        context: dict[str, Any] | None = None,
        memory_mode: str = "persistent",
    ) -> None:
        from kiro_crew.acp.runtime import time

        self._runtime = runtime
        self.req_id = req_id
        self._future = future
        self._permit = permit
        self.timeout = float(timeout)
        self.context = dict(context or {})
        self.memory_mode = memory_mode
        self._adopter: StartAdopter | None = None
        self.outcome: str | None = None
        self.session_id: str = ""
        self.settled = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.created_at = time.monotonic()
        self._staged_init: deque[JsonRpcMessage] = deque(maxlen=_INIT_NOTIFICATION_BUFFER_LIMIT)
        #: The Bot chat whose start this is (``create_session``'s ``session_key``).
        self.session_key: str = ""
        self._start_token = ""
        self._release_start: Callable[[], None] = lambda: None
        #: Whether the host itself refused this start (``host_refused``) or answered
        #: with no session; any other failure may have left a session running.
        self._host_refused = False

    def start(self) -> "StartCollector":
        if self._task is None:
            from kiro_crew.bot_chat_ending_fence import hold_start, hold_start_record

            # Still a start of the chat until it settles: a stop beside it is not
            # confirmed, and the session it may still produce is on the chat's
            # record under this start's own token, with the snapshot it took.
            self._release_start = hold_start(self.session_key)
            if self.session_key:
                self._start_token = hold_start_record(
                    self._runtime, self.session_key, str(self.req_id)
                )
            self._task = asyncio.ensure_future(self._run())
            self._task.add_done_callback(lambda _t: self._release_start())
        return self

    @property
    def is_settled(self) -> bool:
        return self.settled.is_set()

    def adopt(self, adopter: StartAdopter) -> bool:
        """Register who takes the session if it arrives late; False once settled."""
        if self.is_settled:
            return False
        self._adopter = adopter
        return True

    def gate_released(self) -> bool:
        return self._permit is None or self._permit.released

    def seed_init_frames(self, staged: "deque[JsonRpcMessage]") -> None:
        """Copy the frames the timed-out start already staged into this collector.

        A copy, not a move: a CONCURRENT start's frames sit in the same runtime
        deque and only the id inside a frame says whose it is, so both holders
        keep every candidate and each claims by id (:meth:`take_init_frames`).
        """
        self._staged_init.extend(staged)

    def stage_init_frame(self, msg: JsonRpcMessage) -> None:
        """Hold one MCP-init frame that may belong to this start's late session.

        Held HERE rather than in the runtime's own staging deque because
        ``_mcp_init_progress`` reads that one un-keyed, by server NAME: a frame
        left there past its own init scope would be reported as the next
        session-start timeout's progress, which is the one diagnostic that has to
        stay attributable.
        """
        self._staged_init.append(msg)

    def take_init_frames(self, session_id: str) -> list[JsonRpcMessage]:
        """Take the staged frames that name *session_id*, leaving the rest."""
        matched, self._staged_init = _split_init_frames(self._staged_init, session_id)
        return matched

    def drop_init_frames(self) -> None:
        """Forget the staged frames: no claimant is left."""
        self._staged_init.clear()

    def _keep_unsettled(self, outcome: str) -> None:
        """Keep what this start left for its Bot chat once it settled
        (``bot_chat_ending_fence.keep_unsettled_start``): an adopted session a stop
        ran beside goes to the close retry, as a recorded start's result does; a late
        session whose teardown did not run or was not confirmed, and an answer that
        never came while the host may hold a session, are kept until evidence
        settles them. A refusal the host answered left nothing."""
        from kiro_crew.bot_chat_ending_fence import (
            keep_unsettled_start,
            settle_start_record,
            start_outran,
        )

        key, sid = self.session_key, self.session_id
        if not key:
            return
        if self._start_token:
            # This start's own record and token (``hold_start_record``) settle by
            # this start's answer alone: an adopted session is bound to its own
            # snapshot, a late one kept until its close is confirmed, no answer
            # leaves the token, and a refusal leaves nothing.
            if outcome == START_OUTCOME_ADOPTED or sid:
                closed = None if outcome == START_OUTCOME_TORN_DOWN else False
            else:
                # No session: only the host's own refusal settles it; a local
                # failure (a frame too large, a lost connection) or no answer stays.
                closed = True if self._host_refused else None
            settle_start_record(self._runtime, key, self._start_token, sid, closed)
        elif outcome == START_OUTCOME_ADOPTED:
            if start_outran(key):
                keep_unsettled_start(self._runtime, key, sid, closed=False)
        elif sid:
            closed = None if outcome == START_OUTCOME_TORN_DOWN else False
            keep_unsettled_start(self._runtime, key, sid, closed=closed)
        elif not self._host_refused:
            keep_unsettled_start(self._runtime, key, "")

    async def _run(self) -> None:
        from kiro_crew.acp.runtime import AcpRuntimeDead, AcpSessionHandle, time

        outcome = START_OUTCOME_ERROR
        try:
            try:
                resp = await asyncio.wait_for(asyncio.shield(self._future), timeout=self.timeout)
            except asyncio.TimeoutError:
                self._runtime._pending_requests.pop(self.req_id, None)
                if not self._future.done():
                    self._future.cancel()
                # A dead runtime is dead whichever clock fired first. ``_mark_dead``
                # resolves this future with ``AcpRuntimeDead``, so the arm below
                # names the death only when that resolution WON the race against
                # this timeout -- and on a slow host it loses, which would report
                # the one outcome an operator can act on ("the process is gone")
                # as the one they cannot ("it never answered"). The runtime's own
                # flag is not a clock, so read that instead of ordering two.
                if self._runtime._dead:
                    outcome = START_OUTCOME_RUNTIME_DEAD
                    logger.warning(
                        "start collector: session/new req_id=%d unanswered after %gs and the "
                        "runtime is dead; settling as runtime_dead",
                        self.req_id,
                        self.timeout,
                    )
                    return
                outcome = START_OUTCOME_ABANDONED
                logger.warning(
                    "start collector: session/new req_id=%d never answered within %gs; "
                    "attempt abandoned",
                    self.req_id,
                    self.timeout,
                )
                return
            except AcpRuntimeDead:
                outcome = START_OUTCOME_RUNTIME_DEAD
                return
            except Exception as exc:
                from kiro_crew.acp.session_handle_runtime_contract import host_refused

                self._host_refused = host_refused(exc)
                logger.debug(
                    "start collector: session/new req_id=%d failed late",
                    self.req_id,
                    exc_info=True,
                )
                return
            session_id = str((resp or {}).get("sessionId") or "")
            self.session_id = session_id
            if not session_id:
                self._host_refused = True  # the host answered and named no session
                return
            adopted = False
            closed_inside = False
            if self._adopter is not None:
                # Unclaimed while the adopter runs, as on the direct path: each
                # refusal in ``_finish_create_session`` ends with
                # ``terminate_session``, which discards the id and unregisters its
                # queue, so a raise below can tell "already closed" from "open".
                unclaimed = self._runtime._unclaimed_new_sessions
                unclaimed.add(session_id)
                try:
                    adopted = bool(await self._adopter(session_id, resp))
                except Exception:
                    # shortcut: an id that left the unclaimed set and has no
                    # queue reads as "the host's verb went out", true while every
                    # harness's teardown sends it; a ``TeardownPolicy.local_only``
                    # harness needs the collector told whether the verb was sent.
                    closed_inside = (
                        session_id not in unclaimed
                        and session_id not in self._runtime._session_queues
                    )
                    logger.warning(
                        "start collector: adopter for late session %s raised; %s",
                        session_id,
                        "it already closed the session" if closed_inside else "tearing down",
                        exc_info=True,
                    )
                    adopted = False
                finally:
                    # Only while the adopter runs: an adopted handle claims the
                    # id, and the teardown below marks it unclaimed again itself.
                    unclaimed.discard(session_id)
            if adopted:
                outcome = START_OUTCOME_ADOPTED
                return
            try:
                # One close per session: an arm inside the adopter that already
                # tore it down is not repeated.
                if not closed_inside:
                    await self._runtime._teardown_late_session(session_id)
            finally:
                if self.memory_mode != "persistent":
                    await asyncio.to_thread(AcpSessionHandle.cleanup_transcript_files, session_id)
            outcome = START_OUTCOME_TORN_DOWN
        finally:
            self.outcome = outcome
            try:
                self._keep_unsettled(outcome)
            except Exception:  # noqa: BLE001 - the settle below must still run
                logger.warning("start collector: could not keep req_id=%d's session", self.req_id)
            self._release_start()
            # Settled on EVERY outcome: an adopted session already took its own
            # frames, and on any other outcome nothing will ever claim them.
            # Holding them would keep one attempt's registrations alive for the
            # runtime's life.
            self.drop_init_frames()
            released = self._permit.release() if self._permit is not None else False
            self._runtime._start_collectors.pop(self.req_id, None)
            logger.info(
                "start collector settled: req_id=%d outcome=%s session=%s gate_released=%s "
                "after %.1fs",
                self.req_id,
                outcome,
                self.session_id or "-",
                released,
                time.monotonic() - self.created_at,
            )
            self.settled.set()


# Session start (session/new, session/load) gets its own budget because kiro-cli
# blocks the response while it initializes the session's MCP servers, and a
# remote server pending OAuth holds that initialization for its FULL 30s
# authorization wait. _REQUEST_TIMEOUT is also 30s, so sharing it turns session
# start into a race the client usually loses: kiro-cli creates the session, the
# client gives up a beat earlier, and the slot dies. This must stay comfortably
# ABOVE the backend's 30s OAuth wait plus the initialization tail that follows
# it (observed: remaining servers register within ~1s after the wait; a
# 71-server agent with no pending OAuth completes in ~14s) — do NOT "tidy" it
# back down to _REQUEST_TIMEOUT.
# This is the built-in default AND floor; ``agent.session_start_timeout_secs``
# raises it for agents whose MCP fleet legitimately needs longer (see
# _resolve_session_start_timeout below).
_SESSION_NEW_TIMEOUT = 90.0


#: ``agent.start_collect_timeout_secs`` built-in default: how long a
#: StartCollector keeps a timed-out session/new before abandoning the attempt.
_START_COLLECT_TIMEOUT_DEFAULT = 300.0


def _resolve_start_collect_timeout() -> float:
    """Snapshot ``agent.start_collect_timeout_secs`` from config (off-loop caller)."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        return max(10.0, float(cfg.agent.start_collect_timeout_secs))
    except Exception:
        logger.debug("start_collect_timeout_secs unreadable -- using default", exc_info=True)
        return _START_COLLECT_TIMEOUT_DEFAULT


def _resolve_session_start_timeout() -> float:
    """Snapshot ``agent.session_start_timeout_secs`` from config.

    Function-level import (mirrors ``_load_watchdog_settings`` in
    session_handle_watchdog.py) avoids the config -> dashboard -> acp import cycle;
    any failure falls back to the built-in default rather than breaking a
    runtime. The loader clamps the on-disk value to
    [SESSION_START_TIMEOUT_MIN, SESSION_START_TIMEOUT_MAX]; the ``max`` here
    is belt-and-braces so a degraded load can never shrink the budget below
    the built-in floor — a session-start budget under the backend's 30s OAuth
    wait recreates the race that floor exists to prevent.
    """
    try:
        # circular import: config.loader -> dashboard -> session -> acp
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        return max(_SESSION_NEW_TIMEOUT, float(cfg.agent.session_start_timeout_secs))
    except Exception:
        logger.debug("session-start timeout load failed — using default", exc_info=True)
        return _SESSION_NEW_TIMEOUT
