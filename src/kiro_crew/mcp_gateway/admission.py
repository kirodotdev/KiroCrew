"""Daemon-global admission around backend spawn + initialize.

Before this module the gateway daemon had no bound on how many backend
processes it would fork and hand an ``initialize`` at the same time. A pooled key
was deduplicated per key and capped as a RESIDENT count by ``max_backends``; a
private backend was bounded by nothing. A wide session fan-out therefore turned
into hundreds of concurrent ``create_subprocess_exec`` calls on one event loop,
every one of them reading the same interpreter tree off a saturated disk, and
the daemon's own liveness ping missed while it was doing so.

:class:`SpawnGate` is the one bound: a daemon-wide count of spawns in flight,
where "in flight" runs from just before the fork until the backend's first
``initialize`` has resolved (or provably will never arrive). Callers past the
count wait in start order (``kiro_crew.start_priority.StartOrder``, the rule the
gateway's own start queues follow): a spawn a person's session start is waiting
on goes first, first-in first-out within a priority, and a background spawn is
passed at most a bounded number of times. A caller that names no priority is
background. It does not replace ``max_backends`` (resident
ceiling, still enforced by the pool) or the circuit breaker (per-key crash
loop); it sits INSIDE both -- acquired after the per-key spawn lock and after
``CircuitBreaker.allow`` -- so a permit is never held during a breaker cooldown
and no pool lock is held while queued.

Two things about a :class:`Permit` are deliberately separate:

* ``settle(outcome)`` records what the spawn told us about the host --
  ``success`` (initialize completed), ``failure`` (fork or initialize failed
  for a reason that looks like congestion), ``refused`` (the backend started
  and ANSWERED ``initialize`` with an error, such as an app server whose
  upstream sign-in expired: that server's own fault, so it is counted but is
  never pressure evidence) or ``neutral`` (nothing learned: the
  caller was cancelled, a prewarmed backend nobody initialised, a client that
  never sent ``initialize``). It is exactly-once: the first outcome sticks.
* ``release()`` frees the slot. Idempotent, and it settles ``neutral`` first
  if nothing was recorded, so a permit can never leak a slot or a verdict.

Capacity is FIXED in this module: ``set_capacity`` is the seam the adaptive
controller plugs into later, clamped to ``[floor, ceiling]``. Raising capacity
wakes queued waiters; lowering it lets in-flight spawns finish and simply admits
fewer afterwards. Outcomes are counted so the controller has its signal.

``close()`` is the drain hook: every queued waiter is failed with
:class:`SpawnGateClosed`, every initialize watcher is cancelled (releasing its
permit as neutral), and later ``acquire`` calls fail immediately. Cancellation
at any boundary is neutral: a caller cancelled after its grant but before it
resumed gives the slot straight back.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Hashable, Optional

from kiro_crew.start_priority import StartOrder, StartPriority

from .backend_handshake import INITIALIZE_DEADLINE_REASON, _effective_initialize_timeout_secs
from .host_budget import HostBudget, HostCharge

logger = logging.getLogger(__name__)

#: Fixed capacity shipped by the gateway's config defaults; the adaptive
#: controller moves the live value between the floor and ceiling later.
DEFAULT_CAPACITY = 4
DEFAULT_FLOOR = 1
DEFAULT_CEILING = 8


def derive_spawn_gate_ceiling(configured_max: int, subagent_ceiling: int) -> int:
    """The spawn gate's ceiling: ``mcp_gateway.spawn_concurrency_max``, raised
    to the subagent ceiling when that is higher.

    The gate bounds how many backend processes fork and initialize at once. Its
    configured ceiling (8 by default) is far below the subagent ceiling
    (``agent.subagent_auto_max``, 32, or an explicit ``agent.max_subagents``),
    so a fan-out the subagent cap admits in full had its backend initializations
    queued behind eight windows: the gate, not memory, became the bound on how
    many subagents could get started. Raising the ceiling to the subagent
    ceiling lets the adaptive controller grow the gate to one backend
    initialization in flight per subagent the cap admits, on clean init
    evidence only; it still STARTS at ``spawn_concurrency_initial``, still
    halves on memory and failing inits (not loop lag, which `GATE_IGNORED_SIGNALS` excludes from the gate's signal set), and never exceeds the larger
    of the two figures. ``subagent_ceiling`` is the value at the daemon's
    launch: like every other ``mcp_gateway`` admission key, the daemon reads it
    once, from its command line.
    """
    configured = max(1, int(configured_max))
    return max(configured, int(subagent_ceiling))


def derive_resident_ceiling(configured_max: int, stubbed_servers: int) -> int:
    """The pool's resident cap: ``mcp_gateway.max_backends``, raised to the
    number of stubbed servers when that is higher.

    Every stubbed server needs at least one pooled backend for any chat to use
    it. With more stubbed servers than the cap (71 against the default 64 on a
    real host), the servers past it were refused for capacity and their tools
    were lost in every chat. Idle backends still drain after
    ``idle_timeout_secs``, so the raised cap costs memory only while the servers
    are in use.
    """
    return max(1, int(configured_max), int(stubbed_servers))


#: How often a queued waiter's ``on_queued`` callback fires while it waits.
#: This is the ``queued`` keepalive cadence a new stub renews its silence
#: timer on; it must stay comfortably below the stub's 25 s silence window.
QUEUED_KEEPALIVE_SECS = 5.0

#: Permit outcomes. Strings rather than an Enum so they serialise into the
#: ``stats`` frame and the audit row unchanged.
OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"
OUTCOME_NEUTRAL = "neutral"
OUTCOME_REFUSED = "refused"
_OUTCOMES = frozenset({OUTCOME_SUCCESS, OUTCOME_FAILURE, OUTCOME_NEUTRAL, OUTCOME_REFUSED})

#: Extra time the initialize watcher grants beyond the backend's own deadline
#: once a handshake is known to be in flight: the backend's timer fires at the
#: deadline and sets the done event; this only has to outlast that.
_INIT_WATCH_GRACE_SECS = 1.0

#: A successful initialize that took at least this fraction of the window its
#: permit waited counts as slow: it nearly outran the permit. The window is the
#: smaller of the backend's effective deadline (``Backend.initialize_timeout_secs``)
#: and ``SPAWN_PERMIT_INIT_WINDOW_SECS``; a handshake that completes after the
#: permit was freed is not seen by the gate at all.
SLOW_INIT_FRACTION = 0.8

#: Longest first-``initialize`` deadline a pool key gets after its spawns were
#: reaped at the deadline (``Admission.initialize_timeout_for``).
INIT_DEADLINE_STRETCH_CAP_SECS = 240.0

#: Most pool keys whose deadline reaps ``Admission`` remembers at once. A key
#: that is reaped and never comes back ready would otherwise stay forever; past
#: this many, the key reaped longest ago is forgotten first.
INIT_DEADLINE_REAP_KEYS_MAX = 256


def _reap_slot(key: Hashable) -> str:
    """A fixed-size name for *key* in ``Admission._deadline_reaps``.

    The key comes from the caller's register frame, so its size is theirs to
    choose; the dict holds this SHA-256 hex digest of its ``repr`` instead.
    """
    return hashlib.sha256(repr(key).encode("utf-8")).hexdigest()


#: The window a spawn permit waits for the backend's first ``initialize``
#: (``SpawnGate.watch_initialize``), shorter than the init deadline itself. The
#: deadline is sized for a slow first ``npx`` / ``uvx`` run; a permit held for
#: all of it would let four hung starts close the gate for minutes.
SPAWN_PERMIT_INIT_WINDOW_SECS = 30.0

#: Window over which slow inits are counted for the snapshot's ``slow_inits``,
#: the gate's own latency evidence for the adaptive controller.
SLOW_INIT_WINDOW_SECS = 60.0

#: How many waiters ``SpawnGate.snapshot`` lists under ``waiting``, from the
#: front of the queue. A deep queue keeps the ``stats`` reply small, and a waiter
#: past this place is far enough back that its exact position changes nothing a
#: reader would do.
SNAPSHOT_WAITING_CAP = 64


class SpawnGateClosed(RuntimeError):
    """The gate was closed for drain; nothing will be admitted again."""


class SpawnGateTimeout(RuntimeError):
    """A waiter's own wait budget ran out before a slot came free.

    ``position`` is where the waiter stood (1-based) when it gave up, which is
    what the rejection frame reports back to the stub.
    """

    def __init__(self, position: int, capacity: int, waited_secs: float) -> None:
        self.position = position
        self.capacity = capacity
        self.waited_secs = waited_secs
        super().__init__(
            f"spawn gate wait budget exhausted after {waited_secs:.0f}s "
            f"(position {position}, capacity {capacity})"
        )


@dataclass(frozen=True)
class QueuePosition:
    """What a waiter is told each keepalive tick."""

    position: int
    capacity: int
    in_flight: int
    waited_secs: float

    def frame(self) -> dict[str, Any]:
        return {
            "type": "queued",
            "position": self.position,
            "capacity": self.capacity,
            "in_flight": self.in_flight,
            "waited_secs": round(self.waited_secs, 1),
        }


def _no_session() -> str:
    return ""


@dataclass(frozen=True)
class QueueTag:
    """Who a queued spawn is for, as the snapshot's ``waiting`` list names it.

    ``server`` is the server's name as its stub registered it. ``session``
    answers :func:`~kiro_crew.mcp_gateway.hashing.queue_session_digest` of the
    session the daemon has attested for the stub's connection, so a reader that
    holds a session key can find its own servers in the list without the list
    carrying anyone's key. It is asked at each snapshot, not once at enqueue: a
    stub's identity can arrive by claim while its spawn queues. It answers empty
    for a spawn with no session yet, a prewarm or a respawn.
    """

    server: str = ""
    session: Callable[[], str] = _no_session


_NO_TAG = QueueTag()


class Permit:
    """One admitted spawn. See the module docstring for settle vs release."""

    __slots__ = ("_gate", "label", "server", "granted_at", "_outcome", "_released")

    def __init__(
        self,
        gate: "SpawnGate",
        label: str,
        granted_at: float,
        server: Optional[Hashable] = None,
    ) -> None:
        self._gate = gate
        self.label = label
        # The server this spawn starts, whatever chat asked: one server started
        # with several env or work-dir variants is several labels but one server.
        self.server: Hashable = label if server is None else server
        self.granted_at = granted_at
        self._outcome: Optional[str] = None
        self._released = False

    @property
    def outcome(self) -> Optional[str]:
        return self._outcome

    @property
    def released(self) -> bool:
        return self._released

    def settle(self, outcome: str, *, host_pressure: bool = False) -> None:
        """Record the outcome exactly once. A second call is ignored.

        ``host_pressure`` marks a failure that is the host's whichever pool
        asked (the OS refused the fork for want of memory, processes or files),
        so it is counted as a pool and a server of its own.
        """
        if outcome not in _OUTCOMES:
            raise ValueError(f"unknown permit outcome {outcome!r}")
        if self._outcome is not None:
            return
        self._outcome = outcome
        if host_pressure:
            self._gate._note_outcome(outcome, object(), object())
        else:
            self._gate._note_outcome(outcome, self.label, self.server)

    def release(self) -> None:
        """Free the slot. Idempotent; settles ``neutral`` if nothing was recorded."""
        if self._released:
            return
        if self._outcome is None:
            self.settle(OUTCOME_NEUTRAL)
        self._released = True
        self._gate._release_slot()


class _Waiter:
    __slots__ = ("future", "label", "enqueued_at", "priority", "tag")

    def __init__(
        self,
        future: "asyncio.Future[None]",
        label: str,
        enqueued_at: float,
        priority: StartPriority,
        tag: QueueTag = _NO_TAG,
    ) -> None:
        self.future = future
        self.label = label
        self.enqueued_at = enqueued_at
        self.priority = priority
        self.tag = tag


OnQueued = Callable[[QueuePosition], Awaitable[None]]
OnSettle = Callable[[str], None]
#: (settle time, pool label, server) of one failed spawn or slow init.
_Settled = tuple[float, Hashable, Hashable]


class SpawnGate:
    """Admission in start order with a movable fixed capacity. Single event loop."""

    def __init__(
        self,
        capacity: int = DEFAULT_CAPACITY,
        *,
        floor: int = DEFAULT_FLOOR,
        ceiling: int = DEFAULT_CEILING,
        clock: Callable[[], float] = time.monotonic,
        on_settle: Optional[OnSettle] = None,
    ) -> None:
        if floor < 1:
            raise ValueError(f"floor must be >= 1, got {floor}")
        if ceiling < floor:
            raise ValueError(f"ceiling {ceiling} must be >= floor {floor}")
        self._floor = floor
        self._ceiling = ceiling
        self._capacity = min(max(int(capacity), floor), ceiling)
        self._clock = clock
        self._on_settle = on_settle
        self._in_flight = 0
        self._order: StartOrder[_Waiter] = StartOrder(lambda w: w.future.done())
        self._closed = False
        self._watchers: set[asyncio.Task[None]] = set()
        self._outcomes: dict[str, int] = {o: 0 for o in _OUTCOMES}
        self._granted = 0
        self._timeouts = 0
        self._cancelled = 0
        # (settle time, permit label, permit server) of failed spawns and of slow
        # successful inits, one window deep: the controller reads how many pools
        # and servers they span.
        self._failures: deque[_Settled] = deque()
        self._slow_inits: deque[_Settled] = deque()

    # -- capacity ------------------------------------------------------------

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def floor(self) -> int:
        return self._floor

    @property
    def ceiling(self) -> int:
        return self._ceiling

    @property
    def in_flight(self) -> int:
        return self._in_flight

    @property
    def queued(self) -> int:
        return len(self._order.waiting())

    @property
    def closed(self) -> bool:
        return self._closed

    def set_capacity(self, capacity: int) -> int:
        """Move the live capacity, clamped to ``[floor, ceiling]``. Returns it.

        A raise admits queued waiters immediately; a cut takes effect as the
        spawns already in flight release. Nothing in flight is ever revoked.
        """
        new = min(max(int(capacity), self._floor), self._ceiling)
        if new != self._capacity:
            logger.info("spawn gate capacity %d -> %d", self._capacity, new)
        self._capacity = new
        self._wake()
        return new

    # -- acquire / release ---------------------------------------------------

    async def acquire(
        self,
        *,
        label: str,
        server: Optional[Hashable] = None,
        deadline: Optional[float] = None,
        on_queued: Optional[OnQueued] = None,
        keepalive_secs: float = QUEUED_KEEPALIVE_SECS,
        priority: StartPriority = StartPriority.BACKGROUND,
        tag: QueueTag = _NO_TAG,
    ) -> Permit:
        """Wait for a slot in start order and return its :class:`Permit`.

        ``server`` names the server the spawn starts, across every pool variant
        of it; ``None`` treats the label as the server.
        ``priority`` is the caller's place in that order (module docstring).
        ``tag`` names the waiter in the snapshot's ``waiting`` list while it queues.
        ``deadline`` is an absolute time on this gate's clock; ``None`` waits
        until admitted or closed. ``on_queued`` runs every ``keepalive_secs``
        while queued and receives the waiter's current position; an exception
        from it abandons the wait (the caller's connection is what usually fails
        there, and there is nobody left to admit).
        """
        if self._closed:
            raise SpawnGateClosed("spawn gate closed")
        now = self._clock()
        if not self._order.waiting() and self._in_flight < self._capacity:
            self._in_flight += 1
            self._granted += 1
            return Permit(self, label, now, server)

        loop = asyncio.get_running_loop()
        waiter = _Waiter(loop.create_future(), label, now, priority, tag)
        self._order.push(priority, waiter)
        try:
            while True:
                now = self._clock()
                remaining: Optional[float] = None
                if deadline is not None:
                    remaining = deadline - now
                    if remaining <= 0:
                        self._timeouts += 1
                        raise SpawnGateTimeout(
                            self._position_of(waiter), self._capacity, now - waiter.enqueued_at
                        )
                tick = keepalive_secs if remaining is None else min(keepalive_secs, remaining)
                try:
                    # ``shield`` keeps a timeout from cancelling the grant
                    # future itself: a grant that lands during the timeout
                    # window is observed on the next loop iteration (or handed
                    # back in the except below), never lost.
                    await asyncio.wait_for(asyncio.shield(waiter.future), timeout=tick)
                    break
                except asyncio.TimeoutError:
                    if waiter.future.done():
                        break
                    if on_queued is not None:
                        await on_queued(self._queue_position(waiter))
        except BaseException:
            if (
                waiter.future.done()
                and not waiter.future.cancelled()
                and waiter.future.exception() is None
            ):
                # Granted while we were leaving: the slot was counted for us,
                # so hand it straight back and wake whoever is next.
                self._cancelled += 1
                self._release_slot()
            else:
                self._cancelled += 1
                self._drop_waiter(waiter)
            raise
        # The grant future may carry SpawnGateClosed.
        waiter.future.result()
        self._granted += 1
        return Permit(self, label, self._clock(), server)

    def _queue_position(self, waiter: _Waiter) -> QueuePosition:
        return QueuePosition(
            position=self._position_of(waiter),
            capacity=self._capacity,
            in_flight=self._in_flight,
            waited_secs=self._clock() - waiter.enqueued_at,
        )

    def _position_of(self, waiter: _Waiter) -> int:
        waiting = self._order.waiting()
        for position, w in enumerate(waiting, start=1):
            if w is waiter:
                return position
        return max(len(waiting), 1)

    def _drop_waiter(self, waiter: _Waiter) -> None:
        self._order.discard(waiter.priority, waiter)
        if not waiter.future.done():
            waiter.future.cancel()

    def _release_slot(self) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        self._wake()

    def _wake(self) -> None:
        if self._closed:
            return
        while self._in_flight < self._capacity:
            picked = self._order.pop_next()
            if picked is None:
                return
            waiter, _priority = picked
            self._in_flight += 1
            waiter.future.set_result(None)

    def _note_outcome(self, outcome: str, pool: Hashable, server: Hashable) -> None:
        self._outcomes[outcome] = self._outcomes.get(outcome, 0) + 1
        if outcome == OUTCOME_FAILURE:
            self._recent(self._failures).append((self._clock(), pool, server))
        if self._on_settle is not None:
            try:
                self._on_settle(outcome)
            except Exception:  # pragma: no cover -- a controller bug must not leak a permit
                logger.exception("spawn gate on_settle hook failed")

    def slow_init_count(self) -> int:
        """Slow successful inits settled in the last ``SLOW_INIT_WINDOW_SECS``."""
        return len(self._recent(self._slow_inits))

    def _recent(self, settled: deque[_Settled]) -> deque[_Settled]:
        """``settled`` with entries older than ``SLOW_INIT_WINDOW_SECS`` dropped."""
        cutoff = self._clock() - SLOW_INIT_WINDOW_SECS
        while settled and settled[0][0] < cutoff:
            settled.popleft()
        return settled

    def _pools_in(self, settled: deque[_Settled]) -> int:
        """How many distinct pools (permit labels) the recent ``settled`` came from."""
        return len({pool for _t, pool, _server in self._recent(settled)})

    def _servers_in(self, settled: deque[_Settled]) -> int:
        """How many distinct servers the recent ``settled`` came from."""
        return len({server for _t, _pool, server in self._recent(settled)})

    # -- initialize watcher --------------------------------------------------

    def watch_initialize(
        self,
        permit: Permit,
        *,
        init_done: asyncio.Event,
        init_state: Callable[[], str],
        process_exited: Callable[[], Awaitable[Any]],
        timeout: float,
        deadline: Optional[float] = None,
        init_refused: Callable[[], bool] = lambda: False,
    ) -> asyncio.Task[None]:
        """Hold ``permit`` through the backend's first ``initialize``.

        ``ready`` is sent to the stub BEFORE the handshake is forwarded (the
        stub forwards kiro-cli's first frame), so the spawn path cannot await
        the handshake inline. This detached task does it: it waits ``timeout``
        for ``init_done``; if the handshake is still in flight at that point and
        ``timeout`` is the backend's own deadline (``deadline`` unset or not
        longer), that deadline is about to fire, so it waits one more window. A
        ``timeout`` shorter than ``deadline`` is the whole hold: a handshake still
        in flight then settles ``neutral`` and frees the slot, and the backend
        keeps its own longer deadline.
        Outcomes: ``ready`` settles ``success``; a failed handshake settles
        ``failure`` -- or ``refused`` when ``init_refused()`` says the backend
        answered ``initialize`` with an error, since a server that starts and
        answers is not a host that cannot start servers -- and, because a
        failed backend is being reaped and may
        survive SIGKILL, holds the permit until ``process_exited`` returns or
        one more ``timeout`` passes; no handshake at all settles ``neutral``
        (an unused prewarm or a client that never initialised is not
        congestion). The permit is released on every exit, cancellation
        included.
        """
        task = asyncio.create_task(
            self._watch_initialize(
                permit, init_done, init_state, process_exited, timeout, deadline, init_refused
            ),
            name=f"mcp-gateway-spawn-gate-watch-{permit.label[:24]}",
        )
        self._watchers.add(task)
        # A task cancelled before its first step never reaches its ``finally``
        # (a drain racing the create_task above), so the release is also a
        # done-callback; ``release`` is idempotent, so the common path pays
        # nothing for it.
        task.add_done_callback(lambda _t: permit.release())
        task.add_done_callback(self._watchers.discard)
        return task

    async def _watch_initialize(
        self,
        permit: Permit,
        init_done: asyncio.Event,
        init_state: Callable[[], str],
        process_exited: Callable[[], Awaitable[Any]],
        timeout: float,
        deadline: Optional[float],
        init_refused: Callable[[], bool],
    ) -> None:
        # The process exiting is the other way the handshake provably never
        # arrives: a private backend is shut down the moment its stub leaves, and a
        # stub that left before ``initialize`` leaves ``init_done`` unset. The
        # permit is freed then, not after the whole ``timeout`` (up to
        # ``SPAWN_PERMIT_INIT_WINDOW_SECS``), so abandoned spawns cannot hold every slot (default
        # capacity four) while the session's real server starts queue behind them.
        exited = asyncio.ensure_future(process_exited())
        try:
            done = await self._wait_event(init_done, timeout, exited)
            if not done and exited.done():
                permit.settle(OUTCOME_NEUTRAL)
                return
            window_is_deadline = deadline is None or timeout >= deadline
            if not done and window_is_deadline and init_state() == "in_flight":
                done = await self._wait_event(init_done, timeout + _INIT_WATCH_GRACE_SECS)
            state = init_state()
            if done and state == "ready":
                permit.settle(OUTCOME_SUCCESS)
                now = self._clock()
                if now - permit.granted_at >= SLOW_INIT_FRACTION * float(timeout):
                    self._recent(self._slow_inits).append((now, permit.label, permit.server))
                return
            if done and state == "failed":
                permit.settle(OUTCOME_REFUSED if init_refused() else OUTCOME_FAILURE)
                with contextlib.suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(process_exited(), timeout=timeout)
                return
            permit.settle(OUTCOME_NEUTRAL)
        finally:
            exited.cancel()
            permit.release()

    @staticmethod
    async def _wait_event(
        event: asyncio.Event, timeout: float, exited: Optional["asyncio.Future[Any]"] = None
    ) -> bool:
        """Wait up to ``timeout`` for ``event``, or for ``exited`` when one is given.

        Returns whether the event is set, so a process that exited with the event
        already set still reads as done.
        """
        waiting: "asyncio.Future[Any]" = asyncio.ensure_future(event.wait())
        try:
            await asyncio.wait(
                [waiting] if exited is None else [waiting, exited],
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            waiting.cancel()
        return event.is_set()

    # -- drain ---------------------------------------------------------------

    async def close(self) -> None:
        """Refuse new admissions, fail every waiter, release every watcher."""
        self._closed = True
        for waiter in self._order.waiting():
            self._order.discard(waiter.priority, waiter)
            waiter.future.set_exception(SpawnGateClosed("spawn gate closed for drain"))
        watchers = list(self._watchers)
        for task in watchers:
            task.cancel()
        if watchers:
            await asyncio.gather(*watchers, return_exceptions=True)
        self._watchers.clear()

    # -- observability -------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        return {
            "capacity": self._capacity,
            "floor": self._floor,
            "ceiling": self._ceiling,
            "in_flight": self._in_flight,
            "queued": self.queued,
            "watchers": len(self._watchers),
            "granted": self._granted,
            "timeouts": self._timeouts,
            "cancelled": self._cancelled,
            "outcomes": dict(self._outcomes),
            "slow_inits": self.slow_init_count(),
            # One server failing or slow is that server, not the host: the
            # controller cuts the gate on these only when they span servers.
            # A server started from several chats is several pools, so the
            # pool counts are kept for display and for older readers only.
            "failing_pools": self._pools_in(self._failures),
            "slow_init_pools": self._pools_in(self._slow_inits),
            "failing_servers": self._servers_in(self._failures),
            "slow_init_servers": self._servers_in(self._slow_inits),
            "closed": self._closed,
            "waiting": self._waiting_entries(),
        }

    def _waiting_entries(self) -> list[dict[str, Any]]:
        """The front of the queue, in serve order, at most ``SNAPSHOT_WAITING_CAP``.

        ``position`` is the one-based place a ``queued`` keepalive reports for the
        same waiter, so a reader of either sees the same number.
        """
        now = self._clock()
        return [
            {
                "position": position,
                "waited_secs": round(now - waiter.enqueued_at, 1),
                "priority": waiter.priority.value,
                "server": waiter.tag.server,
                "session": _tag_session(waiter.tag),
            }
            for position, waiter in enumerate(self._order.waiting()[:SNAPSHOT_WAITING_CAP], start=1)
        ]


def _tag_session(tag: QueueTag) -> str:
    """``tag.session()``, or empty when it raises: a snapshot never fails on a tag."""
    try:
        return str(tag.session() or "")
    except Exception:
        logger.debug("spawn gate waiter tag unreadable", exc_info=True)
        return ""


class Admission:
    """The daemon's admission state, built once in ``run_gatewayd``.

    Bundles the host budget, the spawn gate and the initialize deadline every
    backend is spawned with, plus the reap watchers that release a host charge
    once its process is really gone. ``None`` in place of this object means
    "no admission" -- the shape unit tests that drive ``_acquire_backend``
    directly still use.
    """

    def __init__(
        self,
        *,
        gate: SpawnGate,
        budget: HostBudget,
        initialize_timeout_secs: float,
        spawn_queue_wait_secs: float,
    ) -> None:
        self.gate = gate
        self.budget = budget
        self.initialize_timeout_secs = float(initialize_timeout_secs)
        self.spawn_queue_wait_secs = float(spawn_queue_wait_secs)
        self._reapers: set[asyncio.Task[None]] = set()
        # Pool key digest -> first-``initialize`` deadline reaps in a row, cleared
        # by the key's next handshake that completes (see ``initialize_timeout_for``).
        # Insertion order is reap order, so the oldest entry goes first once the
        # dict holds ``INIT_DEADLINE_REAP_KEYS_MAX`` keys.
        self._deadline_reaps: dict[str, int] = {}

    def initialize_timeout_for(self, key: Hashable) -> float:
        """The first-``initialize`` deadline the next spawn for *key* gets.

        The configured deadline, unless the key's last spawns were reaped at it.
        A reaped backend is killed, so its respawn starts cold again; on a host
        whose cold start takes a little longer than the deadline (a slow disk, a
        file scanner, every session's backends starting at once), each attempt
        would be reaped at the same point and the server would never start. Each
        reap in a row doubles the next deadline, up to
        ``INIT_DEADLINE_STRETCH_CAP_SECS``. A configured value above the cap is
        never lowered, and a backend that never answers still fails, only later.
        """
        base = _effective_initialize_timeout_secs(self.initialize_timeout_secs)
        reaps = self._deadline_reaps.get(_reap_slot(key), 0)
        if reaps <= 0:
            return self.initialize_timeout_secs
        return max(base, min(base * (2**reaps), INIT_DEADLINE_STRETCH_CAP_SECS))

    def track_initialize(
        self,
        key: Hashable,
        *,
        init_done: asyncio.Event,
        outcome: Callable[[], tuple[str, Optional[str]]],
        process_exited: Callable[[], Awaitable[Any]],
    ) -> None:
        """Count *key*'s deadline reaps from one backend's first handshake.

        *outcome* returns the backend's ``(init state, dead reason)`` once
        *init_done* is set. A handshake that completed clears the count; one
        reaped at the deadline adds one. Anything else (a crash, a client that
        left before ``initialize``) leaves the count as it was. Ends when the
        process exits, so a backend that never handshakes holds no task.
        """

        async def _note() -> None:
            exited = asyncio.ensure_future(process_exited())
            done = asyncio.ensure_future(init_done.wait())
            try:
                await asyncio.wait({exited, done}, return_when=asyncio.FIRST_COMPLETED)
                if not init_done.is_set():
                    return
                state, reason = outcome()
                slot = _reap_slot(key)
                if state == "ready":
                    self._deadline_reaps.pop(slot, None)
                elif state == "failed" and (reason or "").startswith(INITIALIZE_DEADLINE_REASON):
                    reaps = self._deadline_reaps.pop(slot, 0)
                    self._deadline_reaps[slot] = min(reaps + 1, 8)
                    while len(self._deadline_reaps) > INIT_DEADLINE_REAP_KEYS_MAX:
                        del self._deadline_reaps[next(iter(self._deadline_reaps))]
            finally:
                exited.cancel()
                done.cancel()

        task = asyncio.create_task(_note(), name="mcp-gateway-init-deadline-track")
        self._reapers.add(task)
        task.add_done_callback(self._reapers.discard)

    def track_process(
        self, charge: HostCharge, process_exited: Callable[[], Awaitable[Any]]
    ) -> None:
        """Release ``charge`` when ``process_exited`` returns -- and not before.

        ``Backend.shutdown`` can return with the process still alive after a
        SIGKILL; ``process.wait()`` cannot, so that is what the charge follows.
        """

        async def _reap() -> None:
            try:
                await process_exited()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover -- wait() on a dead child never raises
                logger.debug("host budget reap watcher failed", exc_info=True)
            finally:
                charge.release()

        task = asyncio.create_task(
            _reap(), name=f"mcp-gateway-host-budget-reap-{charge.label[:24]}"
        )
        self._reapers.add(task)
        # Same reasoning as the initialize watcher: a cancel before the first
        # step skips ``finally``, and a charge must never outlive its reaper.
        task.add_done_callback(lambda _t: charge.release())
        task.add_done_callback(self._reapers.discard)

    async def close(self) -> None:
        """Drain: close the gate, cancel reap watchers, drop every charge."""
        await self.gate.close()
        reapers = list(self._reapers)
        for task in reapers:
            task.cancel()
        if reapers:
            await asyncio.gather(*reapers, return_exceptions=True)
        self._reapers.clear()
        self.budget.release_all()

    def snapshot(self) -> dict[str, Any]:
        return {
            "spawn_gate": self.gate.snapshot(),
            "host_budget": self.budget.snapshot(),
            "initialize_timeout_secs": self.initialize_timeout_secs,
            "spawn_queue_wait_secs": self.spawn_queue_wait_secs,
        }
