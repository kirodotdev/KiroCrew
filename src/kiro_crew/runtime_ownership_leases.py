"""The runtime lease table: which session holds which runtime process, and how a start is placed.

:class:`RuntimeOwnership` (one instance, :data:`RUNTIME_OWNERSHIP`) leases a chat or
worker session onto a runtime process, places a start under the per-process burst and
the engine ceiling, spreads starts across processes, and reaps a dead runtime. The
tenancy half (who may kill a runtime) and the module-level API stay in
:mod:`kiro_crew.runtime_ownership`, which callers and tests import and patch; this
module never imports it, and logs under its name.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from kiro_crew import runtime_spread

logger = logging.getLogger("kiro_crew.runtime_ownership")


#: Leases one chat runtime may serve. ONE, so every chat session keeps its own
#: process: at this cap no acquisition can join an occupied runtime, so each
#: release is a last release and hands the process straight back. Raising it is a
#: behaviour change and needs the eligibility rules that decide WHICH sessions
#: may share a process, which do not live here.
CHAT_RUNTIME_CAP = 1


#: How many sessions may be STARTING at once on one shared process before the next
#: arrival goes to another one. A KAS engine is one node process: every session it
#: opens answers its ``session/new`` and connects its MCP servers on that one
#: thread, so a burst of chats placed on one process waits for each other's starts
#: (a test host, 16 chats on one engine: first token at 55 s against 29 s
#: with a process each). A start counts from its lease until its session is up
#: (:meth:`RuntimeOwnership.mark_started`), so a process takes the next chat as
#: soon as one of its starts finishes, not 30 s after it began. It protects the
#: node thread's CPU, not memory, so ``KIROCREW_NO_LIMITS`` does not lift it.
#:
#: Sized from a measurement (a test host, KAS 0.66.117, 11 user MCP servers,
#: K first turns at once all on one engine, K = 4 to 64): the engine connects its
#: sessions' MCP servers one session after another, 1.2-1.6 s each, so the last of K
#: starts waits about K x 1.3 s (K = 64: up to 101 s) and one engine connects 40-50
#: sessions a minute whatever K is. Four places keep a start's wait on its engine
#: near 5 s; more places buy no throughput, more engines do.
START_BURST = 4


#: The longest a start counts as in flight when nothing reports it finished: past
#: the longest MCP readiness wait a start can take (330 s), so a start still
#: connecting keeps its place. With 30 s, starts that took minutes stopped counting
#: and 150-200 joins piled onto each of 5 engines (a 1000-worker run: 454
#: starts timed out connecting).
START_BURST_WINDOW_SECS = 600.0


#: How long a start parked for a place sleeps before it looks again unprompted.
PLACE_RECHECK_SECS = 30.0


#: How long a dead runtime's reap may take, and its sessions' next placement wait.
REAP_BOUND_SECS = 15.0


#: Between two kill attempts on a dead runtime a tenant still holds.
_REAP_RETRY_SECS = 1.0


def _note_place_wait(wait_ms: float) -> None:
    """Count a wait for a start place as start queue time (``turn_timing``, the log)."""
    from kiro_crew import turn_timing
    from kiro_crew.start_priority import START_QUEUE_LOG_MIN_MS, START_QUEUE_START_PLACE

    turn_timing.gate_acquired(START_QUEUE_START_PLACE, wait_ms)
    if wait_ms >= START_QUEUE_LOG_MIN_MS:
        logger.info("session_cold_start stage=queue_wait queue=start_place wait_ms=%.1f", wait_ms)


def start_burst() -> int:
    """:data:`START_BURST`, or no limit (the default, ``limits_off.START_BURST``)."""
    from kiro_crew import limits_off

    return limits_off.UNLIMITED if limits_off.lifted(limits_off.START_BURST) else START_BURST


#: Memory one shared KAS engine is taken to hold for :func:`engine_ceiling`, with its
#: share of the MCP servers (Mac and Linux 32 GB runs: about 200 MB each).
ENGINE_MIB = 200


#: The share of host memory the engines of one key may take.
ENGINE_MEMORY_SHARE = 0.25


#: What founding one shared engine costs against the agent budget's room, in
#: MB (:meth:`RuntimeOwnership._price_founding`); the budget prices a session, not the
#: engine it founds. An 8 GB host's respawn founded 10 KAS engines in 25 s, 347-578 MiB
#: each at founding and most at 509-578 within 15 s (median 509); a 16 GB host's 11 at
#: 238-701, median 518. About 20 starts at 128 MB each founded 4.7-5.3 GB there.
ENGINE_FOUND_MB = 512


def engine_ceiling() -> int:
    """How many engines of one key and class a start burst may found, at least four.

    The start burst founds an engine for every :data:`START_BURST` starts in flight;
    on a 32 GiB Linux host 2000 chats founded 115 engines, 23.8 GB, and the agents
    slice's ``MemoryMax`` killed 33 of them. Past this many, a start joins the engine
    holding the fewest sessions. A quarter of host memory at :data:`ENGINE_MIB` each:
    40 on 32 GiB, about 300 on 247 GiB. ``KIROCREW_NO_LIMITS=start_burst`` lifts it.
    """
    from kiro_crew import limits_off, platform_compat

    if limits_off.lifted(limits_off.START_BURST):
        return limits_off.UNLIMITED
    try:
        total = int(platform_compat.host_total_mib() or 0)
    except Exception:  # noqa: BLE001 - an unreadable host keeps no ceiling
        total = 0
    if total <= 0:
        return limits_off.UNLIMITED
    return max(4, int(total * ENGINE_MEMORY_SHARE) // ENGINE_MIB)


def burst_processes() -> int:
    """How many processes of one key a burst of starts spreads over before it waits.

    One node thread per process, and each answers its sessions' starts one after
    another (a KAS process with 11 MCP servers took 32 concurrent ``session/new`` in
    20 s), so a burst goes as fast as the processes it spreads over. ``cpus // 4``:
    eight on a 32-core host, about 0.27 GiB each. Past that, a start waits for a
    place to free on one of them rather than founding a process for every
    :data:`START_BURST` arrivals, which put a 100-chat burst on 25 processes.
    """
    from kiro_crew import limits_off

    if limits_off.lifted(limits_off.START_PLACES):
        return limits_off.UNLIMITED
    return spread_processes()


def spread_processes() -> int:
    """``cpus // 4``, at least two: the processes :func:`burst_processes` spreads over.

    Also how many warm spares the table keeps (``runtime_spare``), whether or not the
    start-place budget is on.
    """
    from kiro_crew.session_start_sizing import host_capacity

    try:
        cpus = host_capacity().cpus or 0
    except Exception:  # noqa: BLE001 - an unreadable host keeps the floor
        cpus = 0
    return max(2, cpus // 4)


def _now() -> float:
    return time.monotonic()


@runtime_checkable
class OwnedRuntime(Protocol):
    """What this table needs of a runtime: a pid, and whether it is still alive.

    A Protocol rather than an import of the concrete runtime class. The
    agent-SDK boundary gate refuses application code that reaches the ACP layer,
    type-only imports included -- and it is right to, because this module is
    reached FROM below. It is also the honest contract: the table reads a pid and
    asks whether the process is alive, and calls nothing else on what it holds.
    """

    @property
    def pid(self) -> int | None: ...

    def is_alive(self) -> bool: ...


@dataclass
class _Entry:
    """One live runtime and the LEASES held on it.

    Keyed by lease rather than by session key, because a session key is not a
    count. The allocator legitimately starts the same session twice at once (it
    carries a race budget for exactly that), and both starts must be releasable
    on their own: if the two shared one reference, the loser's teardown would
    drop it and the winner's live process would be killed mid-turn.

    Those two starts are nevertheless kept on SEPARATE processes, which is what
    :meth:`admits` is for -- see the note on one session per process below.
    """

    runtime: OwnedRuntime
    key: Hashable
    leases: dict[str, str] = field(default_factory=dict)
    # Closed to joins (:meth:`RuntimeOwnership.close_to_joins`): the process keeps
    # its current holders and dies with the last of them, but no new lease lands.
    closed: bool = False
    #: The leases still starting and when each was minted, for :meth:`starting`.
    minted_at: dict[str, float] = field(default_factory=dict)
    #: The kill timer while this entry is the warm spare (``runtime_spare``).
    spare_timer: Any = None
    #: The cap its last placement used; :meth:`RuntimeOwnership.join_place_free` reads it.
    cap: int = 1
    #: Founded for a person's start (``cpu_lane.PRIORITY`` FOREGROUND), so it takes
    #: only people's starts, and a background start never lands on it (:func:`_person_start`).
    person: bool = False

    def starting(self, now: float) -> int:
        """How many leases here are still starting (at most the window old)."""
        self.minted_at = {
            lease: at
            for lease, at in self.minted_at.items()
            if now - at < START_BURST_WINDOW_SECS and lease in self.leases
        }
        return len(self.minted_at)

    def has_room(self, cap: int) -> bool:
        return not self.closed and len(self.leases) < cap

    def admits(self, session_key: str, *, cap: int) -> bool:
        """Whether a lease for *session_key* may land here: room, and not its own.

        Room alone is not enough. One session key already holding a lease here is
        a start of that session in flight or registered, and a SECOND start of the
        same session on this process resumes the same persisted session id on it.
        That id is one slot in the process: the two loads share the replay counter
        and the session queue, and the load that reads the counter second sees no
        replayed turn and evicts the id -- taking the winning start's live session
        and its response routing with it. So they are kept apart, which is also
        the behaviour when sharing is off and each start spawns its own process.
        """
        return self.has_room(cap) and session_key not in self.leases.values()

    def session_keys(self) -> list[str]:
        return sorted(set(self.leases.values()))


@dataclass
class Acquisition:
    """What :meth:`RuntimeOwnership.acquire` handed back.

    ``lease`` is this acquisition's own handle and the ONLY thing that releases
    it. Two acquisitions -- even for one session key -- get two leases, and the
    runtime dies when the last of them is gone.

    ``joined`` is False for the acquisition that FOUNDED the runtime and True for
    every one that landed on an existing one. Callers use it for the two
    decisions that differ: whether the provider owns the process, and whether
    per-session start work that rewrites process-level state may run.
    """

    runtime: OwnedRuntime
    joined: bool
    leases_on_runtime: int
    lease: str


@dataclass
class _Founding:
    """A spawn in flight for *key*, which same-key arrivals may wait on.

    ``sessions`` holds the session key of the founder plus of every waiter that
    has chosen to wait, so an arrival waits only while the runtime being launched
    will still have room for it. It is a list of keys rather than a count because
    the room question is not the only one: a second start of a session already
    reserved here may not join the runtime being launched (:meth:`_Entry.admits`),
    so waiting for it would only delay the own process it must take -- and for a
    person's foreground claim racing a background start, that wait is exactly the
    one the allocator's priorities exist to avoid.

    ``done`` resolves when the founding ends, published or not, and only tells a
    waiter to look again -- never what it found. ``entry`` is what it published,
    when it did, so a woken waiter takes that entry rather than re-picking.
    """

    key: Hashable
    done: asyncio.Future[None]
    sessions: list[str] = field(default_factory=list)
    entry: _Entry | None = None
    #: The cap of the placement that launched it.
    cap: int = 1
    #: Launched for a person's start: only a person's start waits on it.
    person: bool = False
    #: Its charge on the agent budget's room (:meth:`RuntimeOwnership._price_founding`).
    priced: tuple[float, float] | None = None


def _person_start(session_key: str = "") -> bool:
    """Whether the running start is a person's (``cpu_lane.PRIORITY`` or ``PERSON_PLACEMENT``).

    A workflow step or a spawn_run sub-agent (``runtime_spread.is_busy_key``) is never
    one, even when it starts inside a person's turn and so inherits its priority.

    One KAS engine answers its sessions' starts and turns on one node thread, so a
    person's chat placed beside 100 starting workers waited 14 s for its
    ``session/new`` and 13 s more for its first event, against 3 s alone. People's
    starts and background starts therefore go to engines of their own class.
    """
    from kiro_crew import cpu_lane
    from kiro_crew.start_priority import StartPriority

    if runtime_spread.is_busy_key(session_key):
        return False
    return cpu_lane.PRIORITY.get() is StartPriority.FOREGROUND or cpu_lane.PERSON_PLACEMENT.get()


class RuntimeOwnership:
    """The lease table: which runtimes exist and who still needs them.

    The bookkeeping -- entry list, lease index, last-runtime map, foundings in
    flight -- is only ever read or written in a stretch of code with no ``await``
    in it. On one event loop that is the whole consistency argument: no other
    coroutine can run mid-stretch, so nothing observes a half-made change, and a
    cancellation cannot land inside one.

    ``spawn()`` is the one slow step, and it runs OUTSIDE every such stretch. A
    founding launch therefore holds nothing an unrelated ``acquire`` or
    ``release`` needs: two founding starts on different keys overlap, and a
    teardown elsewhere does not wait out someone else's process launch. A same-key
    arrival that the launching runtime will have room for waits on that founding
    instead of launching a second process; one it will not have room for founds
    concurrently, since waiting would only serialize two launches.
    """

    #: Readings a key with no engine, held by the one-floor pacing, waits before it founds
    #: anyway: the held wait is paused queue time, so this only keeps it under the 1,800 s
    #: start-queue cap (``_START_QUEUE_MAX_SECS``): 40 x 30 s, ~1,200-1,240 s, pinned by a test.
    FLOOR_HOLD_READINGS = 40

    def __init__(self) -> None:
        self._entries: list[_Entry] = []
        self._by_lease: dict[str, _Entry] = {}
        self._last_for_session: dict[str, _Entry] = {}
        self._foundings: list[_Founding] = []
        #: Starts parked until a start place frees (:meth:`_wait_for_a_place`).
        self._place_waiters: list[asyncio.Future[None]] = []
        #: Kills of expired warm spares in flight (``runtime_spare``).
        self._spare_kills: set[asyncio.Task[None]] = set()
        #: Session key -> the reap of the dead-but-alive runtime it was on
        #: (:meth:`_reap_dead`), which its next placement waits for.
        self._reaping: dict[str, asyncio.Task[None]] = {}
        #: The budget reading the last background floor founding went at (:meth:`_price_founding`).
        self._floor_at: float | None = None

    # -- writes --

    async def acquire(
        self,
        key: Hashable,
        session_key: str,
        spawn: Callable[[], Awaitable[OwnedRuntime]],
        *,
        cap: int = CHAT_RUNTIME_CAP,
        clock: Any = None,  # (on_gate_queued, on_gate_acquired): a wait here is queue time
    ) -> Acquisition:
        """Take a LEASE on a runtime, spawning one only when needed.

        Placement: the runtime this session key last landed on, when it is still
        alive, compatible and has room -- which keeps a restart on the process
        its history is on -- then the first compatible runtime with room,
        otherwise ``spawn()``. Compatible means an equal *key*, room means fewer
        than *cap* leases are held on it, and a runtime already serving a lease
        for THIS session key is neither (:meth:`_Entry.admits`).

        Every call mints its OWN lease, including a second call for a session key
        that already holds one. That is the point rather than an oversight: the
        allocator legitimately starts one session twice at once, and each start
        has to be releasable without ending the other. Those two starts land on
        two processes, for the reason :meth:`_Entry.admits` gives: the second one
        spawns no matter how much room the first one's runtime has.

        At ``cap=1`` no entry with a lease has room, so every acquisition spawns
        and serves exactly one lease -- which is the unpooled behaviour, with the
        lease recorded. No arrival ever waits at that cap: the launching runtime
        is already full with its founder.

        A dead runtime is never handed out and never counted: it is dropped on the
        way past, so the caller that finds none alive spawns, and the sessions
        that were on it rejoin through this same path on their own next turn.

        A waiter that wakes re-picks rather than trusting the founding: the new
        runtime may have filled, died, or never been published because its spawn
        raised or was cancelled. A founder's failure is its own; the waiter gets
        no share of it and simply looks again, founding itself if it must.
        """
        # A dead runtime this session was on is dropped, and reaped, before any
        # placement: its live engine would keep owning the session.
        self._drop_dead()
        await self._await_reap(session_key)
        from kiro_crew.agent_budget import AGENT_BUDGET, LIMIT_TTL_SECS

        person = _person_start(session_key)
        held: float | None = None  # the reading a founding was first held past the room at
        while True:
            self._drop_dead()
            entry = self._pick(key, cap=cap, session_key=session_key, person=person)
            if entry is not None:
                return self._mint(entry, session_key, cap=cap, joined=True, held=held)
            founding = next(
                (
                    f
                    for f in self._foundings
                    # A founding takes at most a start burst (START_BURST).
                    if f.key == key
                    and f.person == person
                    and len(f.sessions) < min(cap, start_burst())
                    # Same rule as _Entry.admits, one step earlier: this session
                    # could not join the runtime being launched, so it founds its
                    # own now instead of waiting out a launch it must then leave.
                    and session_key not in f.sessions
                ),
                None,
            )
            if founding is None and self._engines(key, person) >= engine_ceiling() and not person:
                # At the host's engine ceiling a worker's start waits for a place on
                # an engine (a start in flight finishing, a lease going): it is never
                # refused and never piles onto an engine still connecting.
                await self.wait_for_place_change(clock=clock)
                continue
            if founding is None and self._engines(key, person) >= engine_ceiling():
                # At the host's engine ceiling a launch takes past its start burst.
                launches = [
                    f
                    for f in self._foundings
                    if f.key == key
                    and f.person == person
                    and len(f.sessions) < cap
                    and session_key not in f.sessions
                ]
                if launches:
                    founding = min(launches, key=lambda f: len(f.sessions))
            if founding is None:
                if cap > 1 and await self._wait_for_a_place(key, person, cap=cap, clock=clock):
                    continue
                waited = 0.0 if held is None else AGENT_BUDGET.reading_at - held
                overdue = waited >= self.FLOOR_HOLD_READINGS * LIMIT_TTL_SECS  # founds anyway
                fits, priced, room = self._price_founding(key, person, held, AGENT_BUDGET, overdue)
                if not fits:
                    # Past the budget's room a worker's start waits as it does at the
                    # engine ceiling, never refused; a step or sub-agent, which spreads
                    # by count, joins the engine with the fewest instead.
                    entry = self._pick(key, cap=cap, session_key=session_key, spread=False)
                    if entry is not None:
                        return self._mint(entry, session_key, cap=cap, joined=True, held=held)
                    # The room also grows with no place event (a charge ages out, a slot
                    # ends on another key): look again once the next reading is due.
                    if held is None:
                        self._log_founding("held", key, person, room)
                        held = AGENT_BUDGET.reading_at
                    await self.wait_for_place_change(AGENT_BUDGET.reading_due_in(), clock)
                    continue
                break
            founding.sessions.append(session_key)
            try:
                # Shielded: a waiter's cancellation must not cancel the shared
                # signal every other waiter is parked on.
                await asyncio.shield(founding.done)
            finally:
                if not founding.done.done():
                    founding.sessions.remove(session_key)
            # What the founding published, even under another key than this one.
            published = founding.entry
            if (
                published is not None
                and any(e is published for e in self._entries)
                and published.admits(session_key, cap=cap)
                and self._alive(published)
            ):
                return self._mint(published, session_key, cap=cap, joined=True, held=held)
        founding = _Founding(
            key=key,
            done=asyncio.get_running_loop().create_future(),
            sessions=[session_key],
            cap=cap,
            person=person,
            priced=priced,
        )
        self._foundings.append(founding)
        # A launch with room is a place a waiting start may now join.
        self._wake_place_waiters()
        try:
            runtime = await spawn()
            # A runtime whose engine cannot host several chats (a KAS start that
            # fell back to a queueing engine under the sharing preview) is published
            # closed to joins: its founder keeps it, every waiter and later arrival
            # founds its own. It stays closed whatever the cap: the cap is read live
            # at each placement and is not part of the key, so an entry published
            # open at cap 1 would take a joiner once the cap is raised. Only a
            # sharing placement (cap > 1) logs it; the cap-1 registration of every
            # chat with the preview off stays silent.
            closed = getattr(runtime, "chat_joinable", True) is False
            entry = _Entry(runtime=runtime, key=key, closed=closed, person=person)
            if entry.closed and cap > 1:
                logger.warning(
                    "chat-runtime-sharing: runtime pid=%s runs an engine that queues chats; "
                    "published closed to joins",
                    _pid_of(runtime),
                )
            self._entries.append(entry)
            founding.entry = entry
            return self._mint(entry, session_key, cap=cap, joined=False)
        finally:
            # Every way out -- published, raised, cancelled -- clears the marker
            # and wakes the waiters, or they park on a launch that never ends.
            self._foundings = [f for f in self._foundings if f is not founding]
            if founding.entry is None:
                AGENT_BUDGET.drop_founding(founding.priced)  # it founded nothing
            if not founding.done.done():
                founding.done.set_result(None)
            self._wake_place_waiters()

    @staticmethod
    def _pause_start_clock(clock: Any) -> float:
        """Pause a start's clock (*clock*: its ``(on_gate_queued, on_gate_acquired)``, or
        ``None``) before a wait for a place; answers when the wait began."""
        from kiro_crew.start_priority import START_QUEUE_START_PLACE, notify_start_queue

        if clock is not None:
            notify_start_queue(logger, clock[0], START_QUEUE_START_PLACE)
        return time.monotonic()

    @staticmethod
    def _resume_start_clock(clock: Any, started: float) -> None:
        """Resume it after the wait, adding the time since *started* to its queue time."""
        from kiro_crew.start_priority import START_QUEUE_START_PLACE, notify_start_queue

        if clock is not None and clock[1] is not None:
            waited_ms = (time.monotonic() - started) * 1000.0
            # A bare call: given (ms, queue), notify_start_queue would also count the wait
            # in turn_timing, which _note_place_wait already does for this queue.
            notify_start_queue(logger, lambda: clock[1](waited_ms, START_QUEUE_START_PLACE))

    def _mint(
        self, entry: _Entry, session_key: str, *, cap: int, joined: bool, held: float | None = None
    ) -> Acquisition:
        if held is not None:  # a start held past the room leaves by joining
            self._log_founding("joined", entry.key, entry.person, None)
        from kiro_crew import runtime_spare

        runtime_spare.claimed(entry)
        lease = uuid.uuid4().hex
        entry.cap = cap
        entry.leases[lease] = session_key
        entry.minted_at[lease] = _now()
        self._by_lease[lease] = entry
        self._last_for_session[session_key] = entry
        logger.info(
            "runtime_ownership outcome=%s pid=%s leases=%d cap=%d runtimes=%d",
            "joined" if joined else "spawned",
            _pid_of(entry.runtime),
            len(entry.leases),
            cap,
            len(self._entries),
        )
        return Acquisition(
            runtime=entry.runtime,
            joined=joined,
            leases_on_runtime=len(entry.leases),
            lease=lease,
        )

    def mark_started(self, lease: str | None) -> None:
        """*lease*'s session is up: its process may take the next start."""
        entry = self._by_lease.get(lease) if lease else None
        if entry is not None:
            entry.minted_at.pop(lease, None)  # type: ignore[arg-type]
        self._wake_place_waiters()

    def _wake_place_waiters(self) -> None:
        waiters, self._place_waiters = self._place_waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def _wait_for_a_place(
        self, key: Hashable, person: bool, *, cap: int, clock: Any = None
    ) -> bool:
        """Park while this key's processes of *person*'s class are all starting and the
        budget is spent: a start counts only the engines :meth:`_pick` could give it.

        True after a wait (look again); False to found a process now. The wait is
        bounded by :data:`START_BURST_WINDOW_SECS`, after which a start in flight
        stops counting anyway.
        """
        now = _now()
        open_entries = [
            e
            for e in self._entries
            if e.key == key and e.person == person and e.has_room(cap) and self._alive(e)
        ]
        foundings = [f for f in self._foundings if f.key == key and f.person == person]
        if len(open_entries) + len(foundings) < burst_processes():
            return False
        if not any(e.starting(now) for e in open_entries) and not foundings:
            return False
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._place_waiters.append(waiter)
        started = self._pause_start_clock(clock)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), PLACE_RECHECK_SECS)
        except asyncio.TimeoutError:
            return False
        finally:
            if waiter in self._place_waiters:
                self._place_waiters.remove(waiter)
            _note_place_wait((time.monotonic() - started) * 1000.0)
            self._resume_start_clock(clock, started)
        return True

    async def release(self, lease: str, *, keep_spare: bool = False) -> OwnedRuntime | None:
        """Drop ONE lease; return the runtime to kill only if it was the last.

        The runtime is returned rather than killed here so the caller performs
        the teardown it already performs, with its own logging and error
        handling. Returns None while any other lease is outstanding, which is
        what stops one session's close, reset or model switch -- or the teardown
        of a start that lost a same-key race -- from killing a process another
        acquisition is still using.

        At ``cap=1`` there is never another lease, so this always returns the
        runtime and the caller always kills it, exactly as it did before the
        table existed.

        Releasing is not optional for a caller that is about to signal. The gate
        refuses a runtime whose lease is still out, so a kill path that skips its
        release refuses its own teardown and leaks the process.

        Nothing here waits, so a release never queues behind a spawn in flight.

        *keep_spare* (a shared chat's ordinary shutdown): a last release may keep the
        process as the one warm spare instead (``runtime_spare.keep``), and then
        returns None too.
        """
        entry = self._by_lease.pop(lease, None)
        if entry is None:
            return None
        entry.leases.pop(lease, None)
        entry.minted_at.pop(lease, None)
        self._wake_place_waiters()
        if entry.leases:
            # A runtime whose departed sessions leave processes behind (codex: its
            # per-session MCP fleet outlives ``session/close``) takes no new lease
            # once any holder leaves, so it drains and dies with its last holder
            # instead of collecting one leftover fleet per departure. Bounded by the
            # cap: at most cap-1 departed fleets ever wait on one process.
            if getattr(entry.runtime, "chat_closes_on_departure", False) is True:
                entry.closed = True
            logger.info(
                "runtime_ownership outcome=released pid=%s remaining_leases=%d",
                _pid_of(entry.runtime),
                len(entry.leases),
            )
            return None
        from kiro_crew import runtime_spare

        if keep_spare and runtime_spare.keep(self, entry):
            return None
        self._forget_entry(entry)
        logger.info(
            "runtime_ownership outcome=last_release pid=%s",
            _pid_of(entry.runtime),
        )
        return entry.runtime

    async def wait_for_place_change(
        self, bound: float = PLACE_RECHECK_SECS, clock: Any = None
    ) -> None:
        """Return at the next release, start, or launch begun or ended.

        Only says to look again; what changed is :meth:`join_place_free`'s to answer.
        Bounded by :data:`START_BURST_WINDOW_SECS` like every wait here.
        """
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._place_waiters.append(waiter)
        started = self._pause_start_clock(clock)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), bound)
        except asyncio.TimeoutError:
            pass
        finally:
            if waiter in self._place_waiters:
                self._place_waiters.remove(waiter)
            self._resume_start_clock(clock, started)

    # -- reads --

    def join_place_free(self) -> bool:
        """Whether a chat start now would join a shared process rather than found one.

        True when a live shared process (placed at a cap above one, open to joins,
        not drained for age, under its start burst) has room, or a launch in flight
        will. Read before a speculative start to decide whether it needs a founding
        permit; :meth:`acquire` still places it.

        shortcut: answers for ANY key, not the caller's own, because the dashboard
        cannot build a runtime key without the ACP layer. A start predicted to join
        that founds after all is still bounded by the runtime spawn admission; build
        the caller's key here if that guard ever proves too loose.
        """
        self._drop_dead()
        now = _now()
        burst = start_burst()
        person = _person_start()
        for entry in self._entries:
            if (
                entry.cap > 1
                and entry.person == person
                and entry.key is not entry.runtime
                and entry.has_room(entry.cap)
                and self._alive(entry)
                and not self._drained_for_age(entry)
                and entry.starting(now) < burst
            ):
                return True
        return any(
            f.cap > 1 and f.person == person and len(f.sessions) < min(f.cap, burst)
            for f in self._foundings
        )

    def leases_on_pid(self, pid: int) -> int:
        """How many leases LIVE runtimes on *pid* hold, for the kill gate.

        A dead runtime's leases are not counted, and that is the difference
        between a gate and a lock. A process that has already exited cannot be
        harmed by the signal, while refusing to signal it suppresses the reap of
        its zombie and the sweep of the descendants that escaped its group --
        which is the leak the teardown exists to stop. So death releases
        ownership, and only a live process can be defended.
        """
        total = 0
        for entry in self._entries:
            if not entry.leases:
                continue
            if _pid_of(entry.runtime) != pid:
                continue
            if not self._alive(entry):
                continue
            total += len(entry.leases)
        return total

    def close_to_joins(self, pid: int) -> int:
        """Stop new leases landing on the live runtime(s) on *pid*; how many closed.

        For a shared process that must be reclaimed while co-tenants still hold
        it: recycling one co-tenant releases one lease and frees nothing, and a
        recycled or returning chat with the same key would join the same process.
        Closed, every such start founds a new process, and this one drains and is
        killed by the release of its last lease. Never reopened.
        """
        closed = 0
        for entry in self._entries:
            if entry.closed or _pid_of(entry.runtime) != pid or not self._alive(entry):
                continue
            entry.closed = True
            closed += 1
        if closed:
            logger.info("runtime_ownership outcome=closed_to_joins pid=%s", pid)
        return closed

    def lease_keys_on_pid(self, pid: int) -> frozenset[str]:
        """WHICH sessions hold a live lease on *pid*, for the auth boundary.

        The keys, not a count. :meth:`leases_on_pid` answers the kill gate, which
        only needs to know whether anyone would be harmed by a signal; a caller
        deciding whether a DECLARED session key belongs on this process needs the
        names, because a count admits whatever key it is handed.

        The same liveness rule as :meth:`leases_on_pid`, for the same reason: a
        dead runtime's leases are on their way out of the table, and reporting them
        would name sessions on a process that has already exited.

        An EMPTY set is "this table knows of no session here", never "no session
        is here". Every legitimate caller whose lease lives in a table this
        process does not own -- and every caller with no lease at all, which is
        every tenant -- answers empty, so a consumer must treat empty as absence
        of evidence.
        """
        keys: set[str] = set()
        for entry in self._entries:
            if not entry.leases:
                continue
            if _pid_of(entry.runtime) != pid:
                continue
            if not self._alive(entry):
                continue
            keys.update(k for k in entry.leases.values() if k)
        return frozenset(keys)

    def leases_on_runtime(self, runtime: object) -> int:
        """How many leases this exact runtime OBJECT holds, for the kill gate.

        Identity, not pid: it answers for the object the caller is about to kill
        even before that object has a pid, and it cannot be confused by a second
        runtime that later inherits the same number. Dead runtimes are excluded
        for the reason :meth:`leases_on_pid` gives.
        """
        for entry in self._entries:
            if entry.runtime is not runtime:
                continue
            if not entry.leases or not self._alive(entry):
                return 0
            return len(entry.leases)
        return 0

    def keyed_lease_counts(self) -> list[int]:
        """The lease count of each LIVE runtime placed under a compatibility key.

        For telemetry: counts only, never a key, pid or session. A runtime placed
        by chat runtime sharing is keyed by its ``ChatRuntimeKey``; a registration
        lease (``acquire_session_lease``) is keyed by the runtime object itself,
        so ``entry.key is entry.runtime`` tells the two apart without this module
        knowing either key type. Same liveness rule as :meth:`leases_on_pid`.
        """
        return [
            len(entry.leases)
            for entry in list(self._entries)
            if entry.key is not entry.runtime and entry.leases and self._alive(entry)
        ]

    def placed_by_sharing(self, runtime: object) -> bool:
        """Whether this runtime OBJECT is live and placed under a compatibility key.

        The same selection as :meth:`keyed_lease_counts` for one runtime, by
        identity: ``True`` for a process chat runtime sharing placed (founder or
        joiner), ``False`` for one only a registration lease names. For telemetry.
        """
        return any(
            entry.runtime is runtime
            and entry.key is not entry.runtime
            and entry.leases
            and self._alive(entry)
            for entry in list(self._entries)
        )

    def live_keys(self, exclude: object = None) -> list[Hashable]:
        """The key of each LIVE runtime placed under a compatibility key, for diagnostics.

        Same selection as :meth:`keyed_lease_counts`, less the runtime *exclude*.
        A caller logs only which fields differ from its own key, never a value.
        """
        return [
            entry.key
            for entry in list(self._entries)
            if entry.key is not entry.runtime
            and entry.runtime is not exclude
            and self._alive(entry)
        ]

    def held_leases_on_runtime(self, runtime: object) -> int:
        """Leases still recorded on this runtime OBJECT, alive or not, for telemetry.

        Unlike :meth:`leases_on_runtime` this does not drop a dead runtime: a
        process reaped by its exit watcher is already not alive when its death is
        announced, and its leases are what says how many chats it took down. Never
        a kill-gate answer, which must stay live-only.
        """
        return sum(len(e.leases) for e in list(self._entries) if e.runtime is runtime)

    def join_holder_runtime(
        self,
        holder_session_key: str,
        session_key: str,
        accept: Callable[[Hashable, OwnedRuntime], bool],
    ) -> Acquisition | None:
        """A lease for *session_key* on the live runtime *holder_session_key* holds one on.

        Join only: never spawns, and answers None when the holder holds no lease on a
        live, open runtime or *accept* refuses that runtime's key. Not bounded by the
        cap: the caller is a short task the holder's own work asked for, which ends
        and releases before the holder's next turn would need the room.
        """
        self._drop_dead()
        entry = self._last_for_session.get(holder_session_key)
        if (
            entry is None
            or entry.closed
            or holder_session_key not in entry.leases.values()
            or not any(e is entry for e in self._entries)
            or not self._alive(entry)
            or not accept(entry.key, entry.runtime)
        ):
            return None
        return self._mint(entry, session_key, cap=len(entry.leases) + 1, joined=True)

    # -- internals --

    def _pick(
        self,
        key: Hashable,
        *,
        cap: int,
        session_key: str,
        person: bool = False,
        spread: bool = True,
    ) -> _Entry | None:
        """*spread* False: a step joins the engine with the fewest, as past the spread ceiling."""
        sticky = self._last_for_session.get(session_key)
        if (
            sticky is not None
            and any(e is sticky for e in self._entries)
            and sticky.key == key
            and sticky.person == person
            and sticky.admits(session_key, cap=cap)
            and self._alive(sticky)
            and not self._drained_for_age(sticky)
        ):
            return sticky
        now = _now()
        open_entries = []
        bursting = []
        for entry in self._entries:
            if (
                entry.key == key
                and entry.person == person
                and entry.admits(session_key, cap=cap)
                and self._alive(entry)
            ):
                if self._drained_for_age(entry):
                    continue
                if entry.starting(now) >= start_burst():
                    bursting.append(entry)
                    continue
                if not runtime_spread.is_busy_key(session_key):
                    return entry
                open_entries.append(entry)
        if not open_entries:
            # Every engine is mid-burst: found another only below the host's ceiling.
            # At it, a person's start joins the engine holding the fewest sessions;
            # any other start waits for a place (:meth:`acquire`).
            if bursting and person and self._engines(key, person) >= engine_ceiling():
                return min(bursting, key=lambda e: len(e.leases))
            return None
        # A workflow step: spread over engines by the steps each one holds.
        loads = [runtime_spread.busy_count(e.leases.values()) for e in open_entries]
        if not spread:  # held from founding: join the engine with the fewest steps
            return open_entries[loads.index(min(loads))]
        at = runtime_spread.place(
            loads, sum(1 for e in self._entries if e.key == key and not e.closed)
        )
        return None if at is None else open_entries[at]

    def _price_founding(
        self, key: Hashable, person: bool, held: float | None, budget: Any, overdue: bool = False
    ) -> tuple[bool, tuple[float, float] | None, float | None]:
        """(Whether one more founding fits the agent budget's room, its charge, the room).

        A founding costs :data:`ENGINE_FOUND_MB` of the one room session claims draw on
        (``AgentBudget.founding_room_mb``), across every key and class, beside
        :func:`engine_ceiling`; the budget keeps it charged for ``WARM_SECS``. A person's
        start is never held and is still charged. While the room is short, a key and class
        with no live or launching engine founds one (so held starts have an engine to join),
        but at most one such floor founding host-wide per budget reading; the rest look
        again at the next. No reading, or the budget off, holds nothing and records nothing;
        a registration lease, keyed by its running runtime, founds nothing.
        """
        if isinstance(key, OwnedRuntime):
            return True, None, None
        room = budget.founding_room_mb()
        short = room is not None and room < ENGINE_FOUND_MB
        if short and not person:
            # Keys grow with agents, workspaces, models and unique-key starts.
            if self._engines(key, person) or (self._floor_at == budget.reading_at and not overdue):
                return False, None, room
            self._floor_at = budget.reading_at
        kind = ("person" if person else "bound" if overdue else "floor") if short else "priced"
        outcome = ("released_" if held is not None else "") + kind
        self._log_founding(outcome, key, person, room)
        return True, None if room is None else budget.note_founding(ENGINE_FOUND_MB), room

    @staticmethod
    def _log_founding(outcome: str, key: Hashable, person: bool, room: float | None) -> None:
        """One INFO line per founding decision; the key only as a digest (it holds paths, env)."""
        digest = hashlib.sha256(repr(key).encode()).hexdigest()[:10]
        cls = "person" if person else "background"
        after = None if room is None or outcome in ("held", "joined") else room - ENGINE_FOUND_MB
        logger.info(
            "founding=%s key=%s class=%s room_mb=%s after_mb=%s", outcome, digest, cls, room, after
        )

    def _engines(self, key: Hashable, person: bool) -> int:
        """Live engines of *key* and class open to joins, launches in flight included."""
        return sum(
            1 for e in self._entries if e.key == key and e.person == person and not e.closed
        ) + sum(1 for f in self._foundings if f.key == key and f.person == person)

    @staticmethod
    def _drained_for_age(entry: _Entry) -> bool:
        """Close *entry* to joins once its process is past its age ceiling.

        A shared process is recycled by draining, never by a kill that takes its
        co-tenants down: past ``max_age_secs`` it keeps its holders, takes no new
        lease, and dies with the last of them. ``_stale_by_age`` is cheap and does
        no I/O, so it is safe here. RSS is the watchdog's (``rss_limit_for``).
        """
        probe = getattr(entry.runtime, "_stale_by_age", None)
        try:
            aged = callable(probe) and probe() is True
        except Exception:  # noqa: BLE001 - an unreadable age keeps the entry as it is
            return False
        if not aged:
            return False
        entry.closed = True
        logger.info(
            "runtime_ownership outcome=closed_to_joins reason=age pid=%s leases=%d",
            _pid_of(entry.runtime),
            len(entry.leases),
        )
        from kiro_crew.metrics.chat_runtime_share import record_reclaimed

        record_reclaimed("age")
        return True

    @staticmethod
    def _alive(entry: _Entry) -> bool:
        probe = getattr(entry.runtime, "is_alive", None)
        if probe is None:
            return True
        try:
            return bool(probe())
        except Exception:
            return False

    def _drop_dead(self) -> None:
        for entry in list(self._entries):
            if not self._alive(entry):
                orphaned = entry.session_keys()
                self._forget_entry(entry)
                self._wake_place_waiters()  # an engine ended: a held founding looks again
                self._reap_dead(entry.runtime, orphaned)
                if orphaned:
                    logger.warning(
                        "runtime_ownership outcome=dead_runtime_dropped pid=%s sessions=%d",
                        _pid_of(entry.runtime),
                        len(orphaned),
                    )

    def _reap_dead(self, runtime: OwnedRuntime, session_keys: list[str]) -> None:
        """Kill and reap a runtime declared dead whose process still runs.

        A runtime is declared dead on a stalled stdin write with its process
        unreaped. Forgetting its entry drops every lease, so no last release hands
        it back for teardown, and the live engine kept owning its sessions: a new
        engine asked to load one refused it ("loaded in another program").
        Each of *session_keys* waits for this reap before it is placed again
        (:meth:`_await_reap`). Needs a running loop; without one nothing is done.
        """
        process = getattr(runtime, "_process", None)
        kill = getattr(runtime, "kill", None)
        if process is None or getattr(process, "returncode", 0) is not None or kill is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._reap(runtime, process))
        for session_key in session_keys:
            self._reaping[session_key] = task

        def _done(finished: asyncio.Task[None]) -> None:
            for session_key in session_keys:
                if self._reaping.get(session_key) is finished:
                    del self._reaping[session_key]

        task.add_done_callback(_done)

    @staticmethod
    async def _reap(runtime: OwnedRuntime, process: Any) -> None:
        """Kill *runtime* until its process exits, bounded by :data:`REAP_BOUND_SECS`.

        The kill passes the ownership gate like any other; a tenant still on the
        process refuses it, so it is asked again each second until the tenant leaves
        or the bound runs out.
        """
        deadline = _now() + REAP_BOUND_SECS
        while getattr(process, "returncode", 0) is None and _now() < deadline:
            try:
                await runtime.kill(  # type: ignore[attr-defined]
                    expected=True, reason="dead runtime reaped before its sessions move"
                )
            except Exception:  # noqa: BLE001 - a failed kill is retried until the bound
                logger.debug("runtime_ownership: reap of a dead runtime failed", exc_info=True)
            if getattr(process, "returncode", 0) is not None:
                return
            await asyncio.sleep(_REAP_RETRY_SECS)
        if getattr(process, "returncode", 0) is None:
            logger.warning(
                "runtime_ownership outcome=dead_runtime_unreaped pid=%s after %.0fs",
                _pid_of(runtime),
                REAP_BOUND_SECS,
            )

    async def _await_reap(self, session_key: str) -> None:
        """Wait for the reap of the dead runtime *session_key* was on, if one runs."""
        task = self._reaping.get(session_key)
        if task is None or task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), REAP_BOUND_SECS)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - placement goes on
            logger.debug("runtime_ownership: reap wait ended without a reap", exc_info=True)

    def _forget_entry(self, entry: _Entry) -> None:
        """Drop every reference to *entry*, in any order its callers use.

        The session-key index is pruned BY VALUE rather than by asking the entry
        which keys it holds. Those keys are derived from the lease map, and
        ``release`` empties that map before it forgets the entry -- so a
        key-derived prune finds nothing and strands one index row, holding the
        entry and its runtime, per session key. At ``cap=1`` every release is a
        last release, which makes that one stranded row per teardown for the
        gateway's life. Scanning by value costs one pass over an index the size of
        the live session count and cannot be defeated by call order.
        """
        for lease in list(entry.leases):
            if self._by_lease.get(lease) is entry:
                del self._by_lease[lease]
        for session_key, held in list(self._last_for_session.items()):
            if held is entry:
                del self._last_for_session[session_key]
        entry.leases.clear()
        self._entries = [e for e in self._entries if e is not entry]


#: The gateway's one runtime ownership table. A module-level singleton because
#: the ownership question is global: a kill gate can only refuse on behalf of a
#: lease that was taken in the same registry it consults.
RUNTIME_OWNERSHIP = RuntimeOwnership()


def _pid_of(target: object) -> int | None:
    """The pid *target* names, whether it IS one or merely carries one.

    Rejects everything that is not a real, positive, non-init pid. Test
    stand-ins are the sharp edge: a ``Mock`` attribute coerces to 1 through
    ``__index__``, and a pid of 1 or below also selects the ``kill(0)`` /
    ``kill(-n)`` process-group semantics rather than one process.
    """
    pid = target if isinstance(target, int) else getattr(target, "pid", None)
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return None
    return pid
