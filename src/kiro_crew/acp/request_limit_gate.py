"""One gate, shared by every session in this process, for Kiro's per-user request limit.

Kiro answers HTTP 429 with the reason ``USER_REQUEST_RATE_EXCEEDED`` when one user
sends requests faster than the limit allows (``user_rate_limit_errors``). The limit
counts every model and every session of that user, and Kiro publishes no number for
it. A session that re-sends on its own clock competes with every other session for
the same limit, so the pacing is one decision for the whole process.

Every ``session/prompt`` to a Kiro backend (``kas`` and the kiro-cli harness) asks
:func:`admit` before it is written. Until Kiro throttles, the gate only counts the
prompts in flight and holds nothing. A throttle (:func:`note_throttle`, called where
the error frame is read) does two things for the whole process:

* it opens ONE cool-down, :data:`COOL_BASE_SECS` doubled for each throttled window in
  a row up to :data:`COOL_MAX_SECS`, with equal jitter. The shared retry schedule
  (``recovery.policy.LayerPolicy``) draws it. No prompt is admitted until it ends.
* it caps the prompts in flight at half of what was in flight when the throttle came,
  never below :data:`FLOOR` (multiplicative decrease). The limit is learned from
  what the throttles show, not configured.

After the cool-down, waiters start in priority order (:data:`PRIORITY_INTERACTIVE`,
then :data:`PRIORITY_NORMAL`, then :data:`PRIORITY_BACKGROUND`, FIFO inside one),
at most one every :data:`SPACING_SECS` while the cap applies, so a recovering limit
sees a ramp and not the whole queue. A turn a person typed waits out the cool-down
but is never held by the cap: a person waits only while Kiro refuses everyone.
Each :data:`GROW_SECS` with no throttle, while the cap holds work back, the cap
rises by half of itself. After :data:`OPEN_AFTER_SECS` with no throttle and nobody
waiting, the gate forgets the cap and counts only.

The times are short because the limit clears in seconds. The engine retries a refused
request after 3 s and most of those retries go through, so a prompt fails only when
its retries run out, some 6 s after the refusal. By then other prompts have ended, and
the cap can be learned from a handful. A cap that is too low costs every waiter time
until it grows; one that is too high costs one more cool-down.

The cap is soft: a prompt it alone has held for :data:`MAX_CAP_HOLD_SECS` starts
over it, because a turn in flight can be waiting on a sub-agent that waits here.
Such a start still keeps its place in the order and the spacing.

A throttle that lands inside an open cool-down came from a prompt that was already
in flight. It does not cut the cap again, or the burst that one window ends would
take the cap to the floor.

The gate lives in this process, and only a gateway installs it (:func:`install`,
once the gateway is ready); with none installed every call here holds and records
nothing. A second
gateway on the host (a pod) has its own gate. State is guarded by one lock because
:func:`note_throttle` runs wherever an error frame is parsed; waiters are woken on
their own event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import random
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.metrics.events import KIRO_LIMITED_REQUESTS, emit_counter, in_flight_bucket
from kiro_crew.recovery.policy import LayerPolicy

logger = logging.getLogger(__name__)

#: A turn a person typed: never held by the cap, only by the cool-down.
PRIORITY_INTERACTIVE = 0
#: A chat delivery, fleet wake, cron or app turn: the default.
PRIORITY_NORMAL = 1
#: A sub-agent, workflow agent or helper call.
PRIORITY_BACKGROUND = 2
_PRIORITY_NAMES = {
    PRIORITY_INTERACTIVE: "interactive",
    PRIORITY_NORMAL: "normal",
    PRIORITY_BACKGROUND: "background",
}

#: The lowest cap a throttle sets.
FLOOR = 2
#: The first cool-down; it doubles for each throttled window in a row. About the time
#: the engine itself waits before it retries a refused request.
COOL_BASE_SECS = 5.0
#: The longest cool-down drawn.
COOL_MAX_SECS = 30.0
#: The longest wait taken from a throttle that states one. A longer figure is read as
#: this, so one odd frame cannot hold every prompt in the gateway for days.
STATED_WAIT_MAX_SECS = 3600.0
#: The cool-down schedule: the shared retry schedule with the two values above. The
#: throttled windows in a row are its attempt count. The gate never escalates, so
#: ``max_attempts`` is not read.
_COOL_SCHEDULE = LayerPolicy(
    layer="request_limit_gate",
    trigger="Kiro per-user request limit",
    max_attempts=1,
    base_secs=COOL_BASE_SECS,
    max_secs=COOL_MAX_SECS,
)
#: A clean interval that grows the cap by half and ends a throttled streak.
GROW_SECS = 10.0
#: No throttle for this long, and nobody waiting: the cap is dropped.
OPEN_AFTER_SECS = 120.0
#: While the cap applies, at most one non-interactive start per this many seconds.
SPACING_SECS = 0.5
#: A hold this long tells the turn's listener once (a chat appends one notice row).
NOTICE_AFTER_SECS = 3.0
#: The cap is soft: a prompt the cap alone has held this long starts over it, in
#: its turn and spaced. A turn in flight can wait on a sub-agent that waits at the
#: gate, and a hard cap would hold both forever. The cool-down is never soft.
MAX_CAP_HOLD_SECS = 180.0
#: The longest a waiter sleeps before it reads the state again.
_RECHECK_SECS = 5.0

#: How long a chat turn that Kiro throttled keeps re-sending through the gate
#: (``agent.request_limit_wait_secs`` overrides it).
DEFAULT_WAIT_SECS = 900.0

#: Kiro backends: ``kas`` and the kiro-cli harness, whose runtime id is ``""``.
GATED_BACKENDS = frozenset({ACP_BACKEND_KAS, ACP_BACKEND_KIRO})

_priority: contextvars.ContextVar[int] = contextvars.ContextVar(
    "kirocrew_request_priority", default=PRIORITY_NORMAL
)
#: ``(queued, done)``: ``queued()`` when a prompt starts to wait, ``done(waited_ms)``
#: when it stops, however it stops. A sub-agent pauses its start clock with them.
_wait_watch: contextvars.ContextVar[tuple[Callable[[], None], Callable[[float], None]] | None] = (
    contextvars.ContextVar("kirocrew_request_wait_watch", default=None)
)


@dataclass(frozen=True)
class _TaskBinding:
    """What :func:`bind` set, and the task that set it."""

    task: asyncio.Task[Any] | None
    level: int
    listener: Callable[[float], None] | None
    watch: tuple[Callable[[], None], Callable[[float], None]] | None
    expiry: tuple[Callable[[], float], Callable[[], None]] | None = None
    send: tuple[Callable[[], Awaitable[None]], Callable[[], None]] | None = None


#: A task copies its parent's context when it starts, so a task that a bound chat
#: turn starts, such as a tool-risk check, carries this value too. Only the task
#: that called :func:`bind` reads it. Every other task reads the two values above and
#: has no hold listener.
_task_binding: contextvars.ContextVar[_TaskBinding | None] = contextvars.ContextVar(
    "kirocrew_request_task_binding", default=None
)


def _running_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _bound_here() -> _TaskBinding | None:
    """The :func:`bind` values when the running task set them, else None."""
    binding = _task_binding.get()
    if binding is None or binding.task is not _running_task():
        return None
    return binding


def _current_listener() -> Callable[[float], None] | None:
    bound = _bound_here()
    return bound.listener if bound is not None else None


def _current_watch() -> tuple[Callable[[], None], Callable[[float], None]] | None:
    bound = _bound_here()
    return bound.watch if bound is not None else _wait_watch.get()


def _current_expiry() -> tuple[Callable[[], float], Callable[[], None]] | None:
    bound = _bound_here()
    return bound.expiry if bound is not None else None


def _wait_left(expiry: tuple[Callable[[], float], Callable[[], None]] | None) -> float | None:
    """The seconds a prompt bound to *expiry* can still wait, or None for no limit."""
    if expiry is None:
        return None
    try:
        return max(0.0, float(expiry[0]()))
    except Exception:
        logger.debug("request limit wait budget failed", exc_info=True)
        return None


def _expire(expiry: tuple[Callable[[], float], Callable[[], None]] | None) -> None:
    """Tell the caller of :func:`bind` that its prompt is not sent."""
    if expiry is None:
        return
    try:
        expiry[1]()
    except Exception:
        logger.debug("request limit wait expiry failed", exc_info=True)


def current_priority() -> int:
    bound = _bound_here()
    return bound.level if bound is not None else _priority.get()


def set_task_wait_watch(queued: Callable[[], None], done: Callable[[float], None]) -> None:
    """Report the running task's waits at the gate to *queued* and *done*.

    Task-scoped like :func:`set_task_priority`. Each is called on the loop, outside
    the gate's lock, and an exception from either is logged and dropped.
    """
    _wait_watch.set((queued, done))


def _call_watch(index: int, *args: Any) -> None:
    watch = _current_watch()
    if watch is None:
        return
    try:
        watch[index](*args)
    except Exception:
        logger.debug("request limit wait watch failed", exc_info=True)


def set_task_priority(level: int) -> None:
    """Set the priority for the rest of the running task.

    For a task that is one unit of work, such as a sub-agent run: a task runs in its
    own copy of the context, so the value never reaches the task that started it.
    """
    _priority.set(int(level))


def bind(
    level: int,
    listener: Callable[[float], None] | None = None,
    watch: tuple[Callable[[], None], Callable[[float], None]] | None = None,
    expiry: tuple[Callable[[], float], Callable[[], None]] | None = None,
    send: tuple[Callable[[], Awaitable[None]], Callable[[], None]] | None = None,
) -> contextvars.Token[_TaskBinding | None]:
    """Set this task's priority, hold listener, wait watch and wait expiry until :func:`unbind`.

    For a caller whose prompts run across a long body that one ``with`` cannot wrap.
    *watch* is a ``(queued, done)`` pair as :func:`set_task_wait_watch` takes.
    *expiry* is a ``(left, expired)`` pair. ``left()`` is read once when a prompt
    reaches the gate and gives the seconds that a wait can last. When none are left
    then, or they pass before the gate lets the prompt go, ``expired()`` is called and
    the admission ends as an aborted :class:`Ticket`, so nothing is sent. A gate that
    is off reads no expiry. *send* is ``(before, going_out)``: what the transport awaits last
    before it writes a prompt (:func:`before_send`), and what it calls as the frame goes out
    (:func:`going_out`). Only the calling task reads
    these values. A task it starts gets the values it would get without them, so a
    background call never shows this caller's row.
    """
    return _task_binding.set(
        _TaskBinding(_running_task(), int(level), listener, watch, expiry, send)
    )


def unbind(token: contextvars.Token[_TaskBinding | None]) -> None:
    try:
        _task_binding.reset(token)
    except ValueError:
        # Made in another context (a copied one): nothing of this task to undo.
        logger.debug("request limit gate: token from another context", exc_info=True)


#: How long one read of the gate's config keys is reused where no config watcher
#: runs. Such a read stats the config files and can rebuild the config.
_CONFIG_TTL_SECS = 5.0
_config_cache: dict[str, tuple[float, Any]] = {}


def _config_value(name: str, default: Any) -> Any:
    """``agent.<name>`` from the live config, or *default* when it cannot be read.

    Admission asks for every prompt on the event loop. In a gateway the answer is
    the config watcher's snapshot (``config.live``), an attribute read with no file
    access; the watcher reloads the config off the loop. Only a process with no
    watcher reads through ``config.load_memo``, at most once per
    :data:`_CONFIG_TTL_SECS`.
    """
    try:
        from kiro_crew.config import live

        snap = live.snapshot()
    except Exception:
        logger.debug("request limit gate: no config snapshot", exc_info=True)
        snap = None
    if snap is not None:
        return getattr(getattr(snap, "agent", None), name, default)
    now = time.monotonic()
    cached = _config_cache.get(name)
    if cached is not None and now - cached[0] < _CONFIG_TTL_SECS:
        return cached[1]
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        value = load_memo.memoized(
            f"agent.{name}", KiroCrewConfig.load, lambda cfg: getattr(cfg.agent, name, default)
        )
    except Exception:
        logger.debug("request limit gate: agent.%s unreadable", name, exc_info=True)
        value = default
    _config_cache[name] = (now, value)
    return value


def gate_enabled() -> bool:
    """``agent.request_limit_gate``: on by default, and on when the config cannot be read."""
    return _config_value("request_limit_gate", True) is True


def wait_secs() -> float:
    """``agent.request_limit_wait_secs``, clamped to 0..86400."""
    try:
        value = float(_config_value("request_limit_wait_secs", DEFAULT_WAIT_SECS))
    except (TypeError, ValueError):
        return DEFAULT_WAIT_SECS
    return min(max(value, 0.0), 86400.0)


@dataclass(eq=False)
class _Waiter:
    priority: int
    seq: int
    owner: object
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event
    since: float
    aborted: bool = False


@dataclass
class Ticket:
    """One admitted (or aborted) prompt. :meth:`release` when the prompt ends."""

    gate: RequestLimitGate | None
    counted: bool = False
    aborted: bool = False
    _released: bool = field(default=False, repr=False)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self.counted and self.gate is not None:
            self.gate._release()


class RequestLimitGate:
    """The process's admission state for Kiro prompts. See the module docstring."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        rng: random.Random | None = None,
        enabled: Callable[[], bool] = gate_enabled,
    ) -> None:
        self._clock = clock
        self._wall = wall
        self._rng = rng or random.Random()
        self._enabled = enabled
        self._lock = threading.Lock()
        self._seq = 0
        self.in_flight = 0
        self.limit: int | None = None
        self.cool_until = 0.0
        self.streak = 0
        #: The last throttle the gate paced. The rules below read it.
        self.last_throttle_at: float | None = None
        #: The last throttle at all, one counted with the switch off included.
        self._last_seen_at: float | None = None
        self._last_grow_at = 0.0
        self._last_admit_at = float("-inf")
        self._waiters: list[_Waiter] = []
        self.throttles_total = 0

    # -- reports -------------------------------------------------------------

    def note_throttle(self, stated_wait_secs: float | None = None) -> None:
        """Kiro throttled one request for the per-user limit.

        *stated_wait_secs* is how long the frame says to wait, None when it says
        nothing. The cool-down never ends before it.
        """
        if not self._enabled():
            # Switched off, the gate only counts the throttle. It learns no cap and
            # opens no cool-down. A gate turned on again keeps only what it learned
            # while it was on, and that ends by itself: the cool-down at its own end,
            # the soft cap after it has held a prompt for 180 s.
            with self._lock:
                self.throttles_total += 1
                self._last_seen_at = self._clock()
                in_flight = self.in_flight
            logger.debug(
                "Kiro per-user request limit: throttled with %d prompt(s) in flight; "
                "the gate is off, so nothing is held",
                in_flight,
            )
            return
        with self._lock:
            now = self._clock()
            self.throttles_total += 1
            self._last_seen_at = now
            stated_end = now + min(max(stated_wait_secs or 0.0, 0.0), STATED_WAIT_MAX_SECS)
            if now < self.cool_until:
                # Same window: an in-flight prompt's throttle. It cuts nothing again, and
                # only a stated wait that ends later moves the end.
                self.last_throttle_at = now
                self.cool_until = self._last_grow_at = max(self.cool_until, stated_end)
                self._wake_all()
                return
            clean_since = max(self.cool_until, self.last_throttle_at or 0.0)
            in_streak = self.last_throttle_at is not None and now - clean_since < GROW_SECS
            self.streak = self.streak + 1 if in_streak else 1
            basis = self.in_flight if self.limit is None else min(self.limit, self.in_flight)
            self.limit = max(FLOOR, basis // 2)
            drawn_end = now + _COOL_SCHEDULE.backoff_secs(self.streak, rng=self._rng)
            self.cool_until = max(drawn_end, stated_end)
            self.last_throttle_at = now
            self._last_grow_at = self.cool_until
            limit, cool_secs, streak, in_flight = (
                self.limit,
                self.cool_until - now,
                self.streak,
                self.in_flight,
            )
            self._wake_all()
        logger.warning(
            "Kiro per-user request limit: %d prompt(s) in flight; cooling for %.0fs, "
            "then a soft cap of %d in flight (throttled window %d in a row)",
            in_flight,
            cool_secs,
            limit,
            streak,
        )

    # -- admission -----------------------------------------------------------

    async def admit(self, owner: object, backend: str, priority: int | None = None) -> Ticket:
        """Wait until a prompt of *owner* on *backend* may be written.

        A backend outside :data:`GATED_BACKENDS` is never counted or held. A
        :class:`Ticket` with ``aborted`` set means :meth:`abort` or the expiry that
        :func:`bind` set ended the wait: nothing may be sent. Cancelling the awaiting
        task leaves the queue too.
        """
        if (backend or "") not in GATED_BACKENDS:
            return Ticket(None)
        level = current_priority() if priority is None else int(priority)
        loop = asyncio.get_running_loop()
        enabled = self._enabled()
        expiry = _current_expiry()
        left = _wait_left(expiry) if enabled else None
        if left is not None and left <= 0.0:
            # The budget ran out before the prompt got here: it is not sent.
            _expire(expiry)
            return Ticket(self, aborted=True)
        with self._lock:
            now = self._clock()
            self._maintain(now)
            # A queued typed turn is ahead too: at a cool-down's end it goes first.
            queued_ahead = level != PRIORITY_INTERACTIVE and any(
                not w.aborted for w in self._waiters
            )
            if not enabled or (not queued_ahead and self._eligible_now(level, now)):
                self._admit_locked(now, level)
                return Ticket(self, counted=True)
            self._seq += 1
            waiter = _Waiter(level, self._seq, owner, loop, asyncio.Event(), now)
            self._waiters.append(waiter)
        listener = _current_listener()
        deadline = None if left is None else waiter.since + left
        told = False
        admitted = False
        _call_watch(0)
        try:
            while True:
                enabled = self._enabled()
                with self._lock:
                    now = self._clock()
                    self._maintain(now)
                    if waiter.aborted:
                        return Ticket(self, aborted=True)
                    # A turn that wakes late can find the cool-down over and its wait
                    # over too. The wait decides then.
                    late = deadline is not None and now > deadline
                    if not enabled or (not late and self._may_go(waiter, now)):
                        self._waiters.remove(waiter)
                        self._admit_locked(now, level)
                        # The next in line reads the state now, not at its recheck.
                        self._wake_all()
                        admitted = True
                        return Ticket(self, counted=True)
                    if deadline is not None and now >= deadline:
                        break
                    pause = self._next_check(waiter, now)
                    if deadline is not None:
                        pause = min(pause, max(0.05, deadline - now))
                    expected = max(0.0, self.cool_until - now)
                    waited = now - waiter.since
                    waiter.event.clear()
                if listener is not None and not told and waited >= NOTICE_AFTER_SECS:
                    told = True
                    try:
                        listener(expected)
                    except Exception:
                        logger.debug("request limit hold listener failed", exc_info=True)
                if not told and listener is not None:
                    pause = min(pause, max(0.05, NOTICE_AFTER_SECS - waited))
                try:
                    await asyncio.wait_for(waiter.event.wait(), timeout=pause)
                except asyncio.TimeoutError:
                    pass
            # The wait ran past the budget that bind() set: the prompt is not sent.
            _expire(expiry)
            return Ticket(self, aborted=True)
        finally:
            if not admitted:
                with self._lock:
                    if waiter in self._waiters:
                        self._waiters.remove(waiter)
                    self._wake_all()
            _call_watch(1, max(0.0, self._clock() - waiter.since) * 1000.0)

    def abort(self, owner: object) -> bool:
        """End the wait of *owner*'s prompt, if one waits; True when one did."""
        with self._lock:
            for waiter in self._waiters:
                if waiter.owner is owner and not waiter.aborted:
                    waiter.aborted = True
                    self._wake(waiter)
                    return True
        return False

    def is_waiting(self, owner: object) -> bool:
        with self._lock:
            return any(w.owner is owner and not w.aborted for w in self._waiters)

    def poke(self) -> None:
        """Make every waiter read the state again now, as after a test's clock step."""
        with self._lock:
            self._wake_all()

    def cool_remaining(self) -> float:
        with self._lock:
            return max(0.0, self.cool_until - self._clock())

    def cool_until_wall(self) -> float | None:
        """The cool-down's end in wall-clock seconds, or None when none is open."""
        with self._lock:
            left = self.cool_until - self._clock()
            return self._wall() + left if left > 0 else None

    def _release(self) -> None:
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)
            self._wake_all()

    # -- rules (lock held) ---------------------------------------------------

    def _eligible_now(self, level: int, now: float) -> bool:
        if now < self.cool_until:
            return False
        if level == PRIORITY_INTERACTIVE or self.limit is None:
            return True
        return self.in_flight < self.limit and now - self._last_admit_at >= SPACING_SECS

    def _may_go(self, waiter: _Waiter, now: float) -> bool:
        if now < self.cool_until:
            return False
        if waiter.priority == PRIORITY_INTERACTIVE:
            return True
        # Priority, then arrival. A queued typed turn is ahead of every other waiter.
        queued = [w for w in self._waiters if not w.aborted]
        if min(queued, key=lambda w: (w.priority, w.seq)) is not waiter:
            return False
        if self.limit is None:
            return True
        if now - self._last_admit_at < SPACING_SECS:
            return False
        # The soft cap: a long hold lifts the in-flight cap, never the order or spacing.
        held_for = now - max(waiter.since, self.cool_until)
        return self.in_flight < self.limit or held_for >= MAX_CAP_HOLD_SECS

    def _next_check(self, waiter: _Waiter, now: float) -> float:
        if now < self.cool_until:
            return max(0.05, min(self.cool_until - now, _RECHECK_SECS))
        if self.limit is not None and waiter.priority != PRIORITY_INTERACTIVE:
            gap = SPACING_SECS - (now - self._last_admit_at)
            if gap > 0:
                return max(0.05, min(gap, _RECHECK_SECS))
        return _RECHECK_SECS

    def _admit_locked(self, now: float, level: int) -> None:
        self.in_flight += 1
        if level != PRIORITY_INTERACTIVE:
            self._last_admit_at = now

    def _maintain(self, now: float) -> None:
        # A waiter whose event loop closed has no task left to take it off the queue,
        # and the queue goes in order, so it would hold every waiter behind it.
        if any(w.loop.is_closed() for w in self._waiters):
            self._waiters = [w for w in self._waiters if not w.loop.is_closed()]
        if self.limit is None or now < self.cool_until:
            return
        last = self.last_throttle_at or 0.0
        if now - last >= OPEN_AFTER_SECS and not self._waiters:
            self.limit = None
            self.streak = 0
            return
        if now - self._last_grow_at >= GROW_SECS:
            self._last_grow_at = now
            held = any(w.priority != PRIORITY_INTERACTIVE for w in self._waiters)
            if held or self.in_flight >= self.limit:
                self.limit += max(1, self.limit // 2)
            if now - last >= GROW_SECS:
                self.streak = 0

    def _wake(self, waiter: _Waiter) -> None:
        try:
            waiter.loop.call_soon_threadsafe(waiter.event.set)
        except RuntimeError:
            pass  # the waiter's loop is closed; its task is gone

    def _wake_all(self) -> None:
        for waiter in self._waiters:
            self._wake(waiter)

    # -- status --------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Plain numbers for ``resource_status`` and logs."""
        enabled = self._enabled()
        with self._lock:
            now = self._clock()
            self._maintain(now)
            waiting = {name: 0 for name in _PRIORITY_NAMES.values()}
            for w in self._waiters:
                if not w.aborted:
                    waiting[_PRIORITY_NAMES.get(w.priority, "normal")] += 1
            cool = max(0.0, self.cool_until - now)
            if cool > 0:
                state = "cooling"
            elif self.limit is not None:
                state = "capped"
            else:
                state = "open"
            return {
                "enabled": bool(enabled),
                "state": state,
                "in_flight": self.in_flight,
                "limit": self.limit,
                "cool_remaining_secs": round(cool, 1),
                "waiting": waiting,
                "throttles_total": self.throttles_total,
                "last_throttle_age_secs": (
                    None if self._last_seen_at is None else round(now - self._last_seen_at)
                ),
            }


_gate_lock = threading.Lock()
_gate: RequestLimitGate | None = None


def snapshot() -> dict[str, Any] | None:
    """The installed gate's :meth:`RequestLimitGate.snapshot`, or None with no gate."""
    current = _gate
    if current is None:
        return None
    try:
        return current.snapshot()
    except Exception:
        logger.debug("request limit gate: snapshot failed", exc_info=True)
        return None


def install(value: RequestLimitGate | None = None) -> RequestLimitGate:
    """Install the process's one gate (the gateway does once it is ready) and return it.

    Until a gate is installed, :func:`admit` holds nothing and :func:`note_throttle`
    records nothing, so a library caller or a test that never boots a gateway keeps
    today's sends exactly.
    """
    global _gate
    with _gate_lock:
        if value is not None or _gate is None:
            _gate = value or RequestLimitGate()
        return _gate


def uninstall() -> None:
    """Drop the installed gate and the cached config reads (gateway shutdown, tests)."""
    global _gate
    with _gate_lock:
        _gate = None
    _config_cache.clear()


async def admit(owner: object, backend: str) -> Ticket:
    """:meth:`RequestLimitGate.admit` on the installed gate; admits at once with none."""
    current = _gate
    if current is None:
        return Ticket(None)
    return await current.admit(owner, backend)


async def before_send() -> None:
    """Await what :func:`bind` set for this task's prompt, if anything; the prompt is not
    sent when it raises.

    Both transports call it as their last wait before the write, on every backend: the
    prompt is built, and nothing is left that can hold it.
    """
    bound = _bound_here()
    if bound is not None and bound.send is not None:
        await bound.send[0]()


def going_out() -> None:
    """Tell what :func:`bind` set for this task's prompt that its frame is written now.

    Both transports call it under the write lock, as their last step before the write: a
    prompt stopped while it waited for that lock never got here, and was not sent.
    """
    bound = _bound_here()
    if bound is not None and bound.send is not None:
        bound.send[1]()


@contextlib.asynccontextmanager
async def admitted(owner: object, backend: str) -> AsyncIterator[Ticket]:
    """:func:`admit` for an ``async with`` block, which releases the ticket when it ends.

    The block runs for an aborted ticket too, so the caller reads ``ticket.aborted``
    first. Releasing an aborted ticket does nothing.
    """
    ticket = await admit(owner, backend)
    try:
        yield ticket
    finally:
        ticket.release()


def note_throttle(stated_wait_secs: float | None = None) -> None:
    """Report one per-user throttle; never raises into the error path."""
    current = _gate
    if current is None:
        return
    try:
        current.note_throttle(stated_wait_secs)
    except Exception:
        logger.warning("request limit gate: throttle report failed", exc_info=True)


def count_limited(cause: str, outcome: str) -> None:
    """Count one request Kiro limited, with the prompts in flight when it did.

    *cause* and *outcome* are ``KIRO_LIMIT_CAUSE_*`` and ``KIRO_LIMIT_OUTCOME_*`` of
    ``metrics.events``. The installed gate counts prompts in flight whether its switch
    is on or off. This only measures: it changes no pacing.
    """
    current = _gate
    in_flight = None if current is None else current.in_flight
    emit_counter(
        KIRO_LIMITED_REQUESTS,
        {"cause": cause, "outcome": outcome, "in_flight": in_flight_bucket(in_flight)},
    )


def abort_waiting(owner: object) -> bool:
    """End *owner*'s wait at the gate; True when it was waiting."""
    current = _gate
    return False if current is None else current.abort(owner)


def active() -> bool:
    """Whether a gate is installed and ``agent.request_limit_gate`` is on."""
    return _gate is not None and gate_enabled()


def cool_until_wall() -> float | None:
    """The open cool-down's end in wall-clock seconds, or None (none open, or no gate)."""
    current = _gate
    if current is None or not gate_enabled():
        return None
    return current.cool_until_wall()


def paces(exc: BaseException) -> bool:
    """Whether the gate paces the re-sends of a turn that *exc* ended.

    True for Kiro's per-user limit on a gated backend while the gate is active. Such
    a turn has one budget, :func:`wait_secs`, and the chat ladder's attempt count does
    not apply. The same frame from another backend keeps that backend's ladder.
    """
    return getattr(exc, "user_rate_limit_gated", False) is True and active()


def recovery_left(ladder_started_at: float, *, now: float | None = None) -> float:
    """Seconds of :func:`wait_secs` left since *ladder_started_at* (``time.monotonic()``).

    ``0.0`` as *ladder_started_at* is a ladder that starts now.
    """
    current = time.monotonic() if now is None else now
    started = current if ladder_started_at <= 0.0 else ladder_started_at
    return max(0.0, wait_secs() - (current - started))


def recovery_open(
    exc: BaseException,
    ladder_started_at: float,
    *,
    delay: float = 0.0,
    now: float | None = None,
) -> bool:
    """Whether a chat turn Kiro throttled for the per-user limit sends again after *delay*.

    True when :func:`paces` holds and the re-send, *delay* seconds from now, still
    goes before :func:`wait_secs` has passed since the ladder's first retry
    (*ladder_started_at*, ``time.monotonic()``; ``0.0`` is a ladder this throttle
    starts). Every re-send waits at the gate, so this sets how long the turn keeps
    its place, never how fast it sends. For a message that Resume can send again, the
    chat binds the rest of the same budget as the re-send's wait expiry (:func:`bind`),
    so the gate never holds that re-send past the budget's end. A re-send that the gate
    does not hold goes when the ladder chose to send it.
    """
    if not paces(exc):
        return False
    return max(0.0, delay) < recovery_left(ladder_started_at, now=now)


def cool_left() -> float:
    """Seconds left of the open cool-down; ``0.0`` with none open or no active gate."""
    current = _gate
    return 0.0 if current is None or not gate_enabled() else current.cool_remaining()


def retry_delay(fallback: float) -> float:
    """The chat ladder's pause before a re-send for the per-user limit.

    With the gate active it holds the re-send for the rest of the cool-down, so the
    ladder waits only what is left of it, at least 1 s; else *fallback*, the ladder's
    own curve.
    """
    return max(1.0, cool_left()) if active() else fallback


__all__ = [
    "DEFAULT_WAIT_SECS",
    "FLOOR",
    "GATED_BACKENDS",
    "PRIORITY_BACKGROUND",
    "PRIORITY_INTERACTIVE",
    "PRIORITY_NORMAL",
    "RequestLimitGate",
    "Ticket",
    "abort_waiting",
    "active",
    "admit",
    "admitted",
    "bind",
    "cool_left",
    "cool_until_wall",
    "count_limited",
    "current_priority",
    "gate_enabled",
    "install",
    "note_throttle",
    "paces",
    "recovery_left",
    "recovery_open",
    "retry_delay",
    "set_task_priority",
    "set_task_wait_watch",
    "snapshot",
    "unbind",
    "uninstall",
    "wait_secs",
]
