"""The runtime fabric's lease table: how a start is placed on a shared process.

:class:`FabricRuntimeOwnership` subclasses main's
:class:`~kiro_crew.runtime_ownership_leases.RuntimeOwnership`. It places a start
under the per-process burst and the engine ceiling, spreads starts across
processes, keeps a warm spare, and reaps a dead runtime. Fabric-only: one instance
is built on the first call of :func:`kiro_crew.runtime_ownership.table` with the
switch on, and main's path never imports this module. It logs under the name of
:mod:`kiro_crew.runtime_ownership`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import cron_wake_fabric, engine_start_load_fabric
from kiro_crew import runtime_ownership_leases as _main
from kiro_crew import runtime_recovery_fabric, runtime_spread, start_waits_fabric
from kiro_crew.agent_budget_price import ENGINE_COST_MB
from kiro_crew.engine_heap_fabric import EngineHeap
from kiro_crew.engine_skill_folders_fabric import FolderId, SkillFolders
from kiro_crew.engine_start_load_fabric import StartLoad
from kiro_crew.runtime_ownership_leases import (
    CHAT_RUNTIME_CAP,
    Acquisition,
    OwnedRuntime,
    _pid_of,
)
from kiro_crew.runtime_spread import spread_processes

logger = logging.getLogger("kiro_crew.runtime_ownership")


#: How many sessions may be STARTING at once on one shared process before the next
#: arrival goes to another one. A KAS engine is one node process: every session it
#: opens answers its ``session/new`` and connects its MCP servers on that one
#: thread, so a burst of chats placed on one process waits for each other's starts
#: (a test host, 16 chats on one engine: first token at 55 s against 29 s
#: with a process each). A start counts from its lease until its session is up
#: (:meth:`RuntimeOwnership.mark_started`), so a process takes the next chat as
#: soon as one of its starts finishes, not 30 s after it began. It protects the
#: node thread's CPU, not memory, so ``limits_off`` never lifts it.
#:
#: Sized from a measurement (a test host, KAS 0.66.117, 11 user MCP servers,
#: K first turns at once all on one engine, K = 4 to 64): the engine connects its
#: sessions' MCP servers one session after another, 1.2-1.6 s each, so the last of K
#: starts waits about K x 1.3 s (K = 64: up to 101 s) and one engine connects 40-50
#: sessions a minute whatever K is. Four places keep a start's wait on its engine
#: near 5 s; more places buy no throughput, more engines do.
START_BURST = 4


#: How many turns may be RUNNING on a person's engine before a new chat goes to another
#: one. One node thread runs every turn of an engine. Measured (32 vCPU Linux host, one
#: engine of 60 chats with 2,000-turn histories, K sending at once, first token p50/p95
#: against a process each): K = 4, +0.7/+1.6 s; K = 8, +4.0/+4.6 s; K = 60, +42/+48 s
#: with the thread 83-88% busy and the host about 5%. Idle chats cost no thread, so an
#: engine still fills to its cap of leases; each further engine holds about 176 MiB.
BUSY_TURNS = 4


#: The longest a start counts as in flight when nothing reports it finished: past
#: the longest MCP readiness wait a start can take (330 s), so a start still
#: connecting keeps its place. With 30 s, starts that took minutes stopped counting
#: and 150-200 joins piled onto each of 5 engines (a 1000-worker run: 454
#: starts timed out connecting).
START_BURST_WINDOW_SECS = 600.0


#: How long a start parked for a place sleeps before it looks again unprompted.
PLACE_RECHECK_SECS = 30.0


#: How long a start waits on the launch another start began before it opens an engine of
#: its own: a person's, and a background one's. A launch takes 1-5 s and fails by itself
#: only after 90 s (``INITIALIZE_TIMEOUT_SECS``). A background launch also queues for its
#: turn to start in a burst of hundreds, so its joiners wait longer.
LAUNCH_WAIT_SECS = 20.0
BACKGROUND_LAUNCH_WAIT_SECS = 120.0


#: How long a dead runtime's reap may take, and its sessions' next placement wait.
REAP_BOUND_SECS = 15.0


#: How many session keys the table keeps the last engine of. Every chat, step and
#: sub-agent an engine served in its hours of life has a key of its own; one forgotten is
#: placed as a new session.
MAX_LAST_ENGINES = 4096


#: Between two kill attempts on a dead runtime a tenant still holds.
_REAP_RETRY_SECS = 1.0


def _note_place_wait(wait_ms: float) -> None:
    """Count one wait for a start place in the turn's ``start_place_wait_ms``."""
    from kiro_crew import turn_timing_fabric

    turn_timing_fabric.place_wait(wait_ms)


def _log_place_waits(parked: list[float]) -> None:
    """Log a start's waits for a place (*parked*, in ms) as one ``queue_wait`` line.

    Written once, as the start leaves :meth:`FabricRuntimeOwnership.acquire`, from
    ``START_QUEUE_LOG_MIN_MS`` summed: a place event on any key wakes every parked
    start, so a line a wait would be one per start and event, where main's start permit
    logs one a start.
    """
    from kiro_crew.start_priority import START_QUEUE_LOG_MIN_MS

    waited_ms = sum(parked)
    if waited_ms >= START_QUEUE_LOG_MIN_MS:
        logger.info(
            "session_cold_start stage=queue_wait queue=start_place wait_ms=%.1f waits=%d",
            waited_ms,
            len(parked),
        )


def start_burst() -> int:
    """:data:`START_BURST`, read at each call."""
    return START_BURST


#: The share of host memory the engines of one key may take, each at
#: ``agent_budget_price.ENGINE_COST_MB``. An engine with few sessions holds less (about
#: 200 MB on Mac and Linux 32 GB runs), so a full set of them takes about a quarter.
ENGINE_MEMORY_SHARE = 0.48


def engine_ceiling() -> int:
    """How many engines of one key and class a start burst may found, at least four.

    The start burst founds an engine for every :data:`START_BURST` starts in flight;
    on a 32 GiB Linux host 2000 chats founded 115 engines, 23.8 GB, and the agents
    slice's ``MemoryMax`` killed 33 of them. Past this many, a person's start joins the
    engine, or the launch, holding the fewest sessions; any other start waits for a place
    (:meth:`FabricRuntimeOwnership.acquire`), never refused. It counts engines open to
    joins (:meth:`FabricRuntimeOwnership._engines`): one closed to joins drains outside it,
    so while draining engines keep their last leases the live total can be past it.
    :data:`ENGINE_MEMORY_SHARE` of host memory over an engine's price: 40 on 32 GiB, about
    300 on 247 GiB.
    No ceiling when the host's memory cannot be read.
    """
    from kiro_crew import limits_off, platform_compat

    try:
        total = int(platform_compat.host_total_mib() or 0)
    except Exception:  # noqa: BLE001 - an unreadable host keeps no ceiling
        total = 0
    if total <= 0:
        return limits_off.UNLIMITED
    return max(4, int(total * ENGINE_MEMORY_SHARE) // ENGINE_COST_MB)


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


def _now() -> float:
    return time.monotonic()


@dataclass
class _Entry(_main._Entry):
    """Main's entry, plus the fabric's start, spare and placement fields."""

    #: The leases still starting and when each was minted, for :meth:`starting`.
    minted_at: dict[str, float] = field(default_factory=dict)
    #: The kill timer while this entry is the warm spare (``runtime_spare``).
    spare_timer: Any = None
    #: The cap its last placement used; :meth:`RuntimeOwnership.join_place_free` reads it.
    cap: int = 1
    #: Founded for a person's start (``cpu_lane.PRIORITY`` FOREGROUND), so it takes
    #: only people's starts, and a background start never lands on it (:func:`_person_start`).
    person: bool = False
    #: Session key -> the session id whose ``session/close`` went unconfirmed here
    #: (:meth:`FabricRuntimeOwnership.note_unconfirmed_close`).
    unconfirmed: dict[str, str] = field(default_factory=dict)
    #: The MCP servers its starts are still connecting (``engine_start_load_fabric``).
    load: StartLoad = field(default_factory=StartLoad)
    #: The skill folders it has read (``engine_skill_folders_fabric``).
    skills: SkillFolders = field(default_factory=SkillFolders)

    def __post_init__(self) -> None:
        self.load.runtime = self.runtime

    def holds_unconfirmed(self, session_key: str) -> bool:
        """Whether this runtime may still hold *session_key*'s session: its close went
        unconfirmed and no later one was answered (``_unconfirmed_teardowns``), or a load of
        it that was given up is not settled and closed (``acp.abandoned_load_fabric``)."""
        sid = self.unconfirmed.get(session_key)
        maybe = ("_unconfirmed_teardowns", "_given_up_loads")
        return bool(sid) and any(sid in getattr(self.runtime, ids, ()) for ids in maybe)

    def running_turns(self) -> int:
        """How many turns run on this engine now, from the set its runtime keeps for its
        frame router (``AcpRuntime.mark_turn_active``: from just before a prompt is written
        until its stream ends). Every session on the engine counts, a background task's too,
        and so does a turn waiting for an approval. Not in it: a turn still being prepared,
        and work the engine runs outside a prompt of ours."""
        return len(getattr(self.runtime, "_turn_active_sessions", ()))

    def starting(self, now: float) -> int:
        """How many leases here are still starting (at most the window old)."""
        self.minted_at = {
            lease: at
            for lease, at in self.minted_at.items()
            if now - at < START_BURST_WINDOW_SECS and lease in self.leases
        }
        return len(self.minted_at)

    def takes_start(self, now: float) -> bool:
        """Whether the arriving start may begin here now: fewer than :data:`START_BURST` starts
        in flight, and few enough of their MCP servers still connecting, or slow ones
        nearly done (``engine_start_load_fabric.StartLoad.takes``)."""
        return self.starting(now) < start_burst() and self.load.takes(now)


@dataclass
class _Founding(_main._Founding):
    """Main's founding, plus the cap, person flag and price of its placement."""

    #: The cap of the placement that launched it.
    cap: int = 1
    #: Launched for a person's start: only a person's start waits on it.
    person: bool = False
    #: Its charge on the agent budget's room (:meth:`RuntimeOwnership._price_founding`).
    priced: tuple[float, float] | None = None
    #: A start gave up waiting on it (:data:`LAUNCH_WAIT_SECS`): no other one joins it.
    stuck: bool = False
    #: The MCP servers the starts on it will connect, and the web ones of them.
    servers: int = 0
    web: int = 0

    def takes_start(self, cap: int) -> bool:
        """:meth:`_Entry.takes_start` for the engine it launches."""
        return len(self.sessions) < min(cap, start_burst()) and engine_start_load_fabric.fits(
            self.servers, self.web
        )


def _person_start(session_key: str = "") -> bool:
    """Whether the running start is a person's (``cpu_lane.PRIORITY`` or ``PERSON_PLACEMENT``).

    The class is the chat's, not the turn's: a person's own chat is a person's start
    whatever turn wakes it (:meth:`FabricRuntimeOwnership.is_person_chat`, which its claim
    puts in ``PERSON_PLACEMENT``). A chat no person opened is one for a turn a person sent.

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


class FabricRuntimeOwnership(_main.RuntimeOwnership):
    """Main's lease table with the fabric's placement, spares and reaping (switch on only)."""

    #: Readings a key with no engine, held by the one-floor pacing, waits before it founds
    #: anyway: the held wait is paused queue time, so this only keeps it under the 1,800 s
    #: start-queue cap (``_START_QUEUE_MAX_SECS``): 40 x 30 s, ~1,200-1,240 s, pinned by a test.
    FLOOR_HOLD_READINGS = 40
    #: Keys past that bound that found an engine at one reading. Many reach it together, and
    #: all at once they took the memory whose shortage held them; four engines at
    #: ``ENGINE_COST_MB`` are inside the budget's ``RESERVE_MB``. The rest go at the next
    #: readings, about 19 of them before the start-queue cap.
    OVERDUE_FOUNDINGS = 4

    def __init__(self) -> None:
        self._entries: list[_Entry] = []  # type: ignore[assignment]  # the fabric's own entries
        self._by_lease: dict[str, _Entry] = {}  # type: ignore[assignment]  # the fabric's own entries
        self._last_for_session: dict[str, _Entry] = {}  # type: ignore[assignment]  # the fabric's own entries
        self._foundings: list[_Founding] = []  # type: ignore[assignment]  # the fabric's own entries
        #: Starts parked until a start place frees (:meth:`_wait_for_a_place`).
        self._place_waiters: list[asyncio.Future[None]] = []
        #: Kills of expired warm spares in flight (``runtime_spare``).
        self._spare_kills: set[asyncio.Task[None]] = set()
        #: The next look at the host's memory while a spare is kept (``runtime_spare``).
        self.spare_watch: asyncio.Task[None] | None = None
        #: Session key -> the reaps of the dead-but-alive runtimes it was on
        #: (:meth:`_reap_dead`), which its next placement waits for.
        self._reaping: dict[str, set[asyncio.Task[None]]] = {}
        #: Every reap that runs: the loop itself holds a task only weakly.
        self._reaps: set[asyncio.Task[None]] = set()
        #: The budget reading the last background floor founding went at (:meth:`_price_founding`).
        self._floor_at: float | None = None
        #: The reading *overdue* starts last founded at, and how many did.
        self._overdue_at: tuple[float | None, int] = (None, 0)
        #: Whether a session key's chat is a person's (``dashboard.person_chats_fabric``);
        #: None until a dashboard binds it.
        self.person_chats: Callable[[str], bool] | None = None
        #: Whether another session opened a session key's chat (the same module).
        self.dispatched_chats: Callable[[str], bool] | None = None
        #: Whether leaving its engine now would end work a session key's session holds
        #: (``session_hibernate.holds_live_work``); None until a dashboard binds it.
        self.live_work: Callable[[str], Awaitable[bool]] | None = None
        #: How full each engine's JavaScript heap is (``engine_heap_fabric``): one that
        #: could not hold one more chat is no place for a start.
        self.heap = EngineHeap()

    def is_person_chat(self, session_key: str) -> bool:
        """Whether *session_key* is a chat a person opened, whatever turn starts it now."""
        return self.person_chats is not None and self.person_chats(session_key)

    def is_dispatched_chat(self, session_key: str) -> bool:
        """Whether *session_key* is a chat another session opened."""
        return self.dispatched_chats is not None and self.dispatched_chats(session_key)

    # -- writes --

    async def acquire(
        self,
        key: Hashable,
        session_key: str,
        spawn: Callable[[], Awaitable[OwnedRuntime]],
        *,
        cap: int = CHAT_RUNTIME_CAP,
        clock: Any = None,  # (on_gate_queued, on_gate_acquired): a wait here is queue time
        loads: str = "",
    ) -> Acquisition:
        """Take a LEASE on a runtime, spawning one only when needed.

        Placement: the runtime this session key last landed on, when it is still
        alive, compatible and has room -- which keeps a restart on the process
        its history is on -- then the first compatible runtime with room (for a
        person's start, one running fewer than :data:`BUSY_TURNS` turns),
        otherwise ``spawn()``. A start burst (:data:`START_BURST`) sends a returning
        chat on as it does any other. A session whose close went unconfirmed goes back
        to the runtime still holding it first (:meth:`_pick`). Compatible means an
        equal *key*, room means fewer than *cap* leases are held on it, and a runtime
        already serving a lease for THIS session key is neither (:meth:`_Entry.admits`).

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

        *loads*: the session id this start resumes, whose history its engine's heap must
        hold (``engine_heap_fabric``). An engine whose heap has no room for it is passed
        over like a full one, so the start takes the next or founds a sibling.

        Every wait here for a place is start queue time (:meth:`_park`), and the
        start's waits are logged once, summed, on its way out: placed, cancelled or
        raised (:func:`_log_place_waits`).
        """
        parked: list[float] = []
        try:
            got = await self._acquire(
                key, session_key, spawn, cap=cap, clock=clock, parked=parked, loads=loads
            )
        finally:
            _log_place_waits(parked)
        runtime_recovery_fabric.placed(session_key)  # a start that failed stays in its wave
        return got

    async def _acquire(
        self,
        key: Hashable,
        session_key: str,
        spawn: Callable[[], Awaitable[OwnedRuntime]],
        *,
        cap: int,
        clock: Any,
        parked: list[float],
        loads: str = "",
    ) -> Acquisition:
        """:meth:`acquire`'s placement; each wait for a place appends to *parked*."""
        from kiro_crew import cpu_lane
        from kiro_crew.agent_budget import AGENT_BUDGET, LIMIT_TTL_SECS

        # By key too: a restart inside a turn runs after its claim reset the flag.
        person = _person_start(session_key) or self.is_person_chat(session_key)
        held: float | None = None  # the reading a founding was first held past the room at
        while True:
            if cap > 1:
                await self.heap.measure(self._entries, session_key, loads)
            # A dead runtime this session was on is dropped, and reaped, before any
            # placement: its live engine would keep owning the session.
            self._drop_dead()
            await self._await_reap(session_key)
            back = runtime_recovery_fabric.place(self, key, session_key, cap, person)
            if back is runtime_recovery_fabric.WAIT:
                recheck = runtime_recovery_fabric.WAIT_RECHECK_SECS
                await self._park(recheck, clock, parked, session_key)
                continue
            entry = back or self._pick(key, cap=cap, session_key=session_key, person=person)
            if entry is not None:
                return self._mint(entry, session_key, cap=cap, joined=True, held=held)
            founding = next(
                (
                    f
                    for f in self._foundings
                    # A founding takes what an engine takes (``takes_start``).
                    if f.key == key and f.person == person and not f.stuck and f.takes_start(cap)
                    # Same rule as _Entry.admits, one step earlier: this session
                    # could not join the runtime being launched, so it founds its
                    # own now instead of waiting out a launch it must then leave.
                    and session_key not in f.sessions
                ),
                None,
            )
            full = founding is None and self._at_ceiling(key, person)
            if full and not person and not self._floor_past_ceiling(key, person, session_key, cap):
                # At the host's engine ceiling a worker's start waits for a place on
                # an engine (a start in flight finishing, a lease going): it is never
                # refused and never piles onto an engine still connecting. A step or
                # sub-agent, which spreads by count, first takes the open engine with the
                # fewest: no engine can be founded for it here.
                entry = self._pick(key, cap=cap, session_key=session_key, spread=False)
                if entry is not None:
                    return self._mint(entry, session_key, cap=cap, joined=True, held=held)
                await self._park(PLACE_RECHECK_SECS, clock, parked, session_key)
                continue
            if full:
                # At the host's engine ceiling a launch takes past its start burst.
                launches = [
                    f
                    for f in self._foundings
                    if f.key == key
                    and f.person == person
                    and not f.stuck
                    and len(f.sessions) < cap
                    and session_key not in f.sessions
                ]
                if launches:
                    founding = min(launches, key=lambda f: len(f.sessions))
            if founding is None:
                if cap > 1 and await self._wait_for_a_place(
                    key, person, cap, clock, parked, session_key
                ):
                    continue
                waited = 0.0 if held is None else AGENT_BUDGET.reading_at - held
                overdue = waited >= self.FLOOR_HOLD_READINGS * LIMIT_TTL_SECS  # founds anyway
                fits, priced, room = self._price_founding(
                    key, person, held, AGENT_BUDGET, overdue, session_key=session_key, cap=cap
                )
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
                    await self._park(AGENT_BUDGET.reading_due_in(), clock, parked, session_key)
                    continue
                break
            servers = engine_start_load_fabric.arriving_servers()
            web = engine_start_load_fabric.arriving_web()
            founding.sessions.append(session_key)
            founding.servers += servers
            founding.web += web
            try:
                # Shielded: a waiter's cancellation must not cancel the shared
                # signal every other waiter is parked on.
                bound = LAUNCH_WAIT_SECS if person else BACKGROUND_LAUNCH_WAIT_SECS
                with cron_wake_fabric.waiting():  # no run time: main waits for no other start
                    await asyncio.wait_for(asyncio.shield(founding.done), bound)
            except asyncio.TimeoutError:
                # The first of its waiters opens an engine and the others join that one.
                founding.stuck = True
            finally:
                if not founding.done.done():
                    founding.sessions.remove(session_key)
                    founding.servers -= servers
                    founding.web -= web
            # What the founding published, even under another key than this one.
            published = founding.entry
            if (
                published is not None
                and any(e is published for e in self._entries)
                and published.admits(session_key, cap=cap)
                and self.heap.admits(published, session_key)  # type: ignore[arg-type]
                and self._alive(published)
            ):
                return self._mint(published, session_key, cap=cap, joined=True, held=held)  # type: ignore[arg-type]
        founding = _Founding(
            key=key,
            done=asyncio.get_running_loop().create_future(),
            sessions=[session_key],
            cap=cap,
            person=person,
            priced=priced,
            servers=engine_start_load_fabric.arriving_servers(),
            web=engine_start_load_fabric.arriving_web(),
        )
        self._foundings.append(founding)
        runtime_recovery_fabric.launching(session_key, founding)
        # A launch with room is a place a waiting start may now join.
        self._wake_place_waiters()
        try:
            if person:  # the launch reads the same class (``launch_fabric.no_person_waits``)
                flag = cpu_lane.PERSON_PLACEMENT.set(True)
            try:
                runtime = await spawn()
            finally:
                if person:
                    cpu_lane.PERSON_PLACEMENT.reset(flag)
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
                    "chat-runtime-sharing: runtime pid=%s takes no other chat (its engine does "
                    "not share chats, or it defers MCP tools); published closed to joins",
                    _pid_of(runtime),
                )
            if cap > 1:
                self.heap.note_engine(runtime)  # the starts waiting on this launch ask next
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
            # A bare call, so notify_start_queue hands turn_timing nothing: the turn's
            # record takes this wait from _note_place_wait (turn_timing_fabric.place_wait).
            notify_start_queue(logger, lambda: clock[1](waited_ms, START_QUEUE_START_PLACE))

    def _mint(  # type: ignore[override]  # takes the fabric's entry
        self,
        entry: _Entry,
        session_key: str,
        *,
        cap: int,
        joined: bool,
        held: float | None = None,
        starting: bool = True,
    ) -> Acquisition:
        """Main's mint. *starting* False: a lease that is no chat start, so it takes none of
        the entry's :data:`START_BURST` places and leaves the cap of its last placement."""
        if held is not None:  # a start held past the room leaves by joining
            self._log_founding("joined", entry.key, entry.person, None)
        from kiro_crew import runtime_spare

        runtime_spare.claimed(entry)
        lease = uuid.uuid4().hex
        entry.leases[lease] = session_key
        if starting:
            entry.cap = cap
            entry.minted_at[lease] = _now()
            entry.load.add(lease, _now())
        self._by_lease[lease] = entry
        self._note_last_engine(session_key, entry)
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

    def _note_last_engine(self, session_key: str, entry: _Entry) -> None:
        """Keep *entry* as *session_key*'s last engine. Past :data:`MAX_LAST_ENGINES` the
        sessions longest off theirs are forgotten, never one that still holds a lease."""
        last = self._last_for_session
        last.pop(session_key, None)
        last[session_key] = entry
        if (over := len(last) - MAX_LAST_ENGINES) > 0:
            seated = {key for each in self._entries for key in each.leases.values()}
            for gone in list(itertools.islice((k for k in last if k not in seated), over)):
                del last[gone]

    def mark_started(
        self, lease: str | None, report: Any = None, also: tuple[str, ...] = ()
    ) -> None:
        """*lease*'s session is up: its process may take the next start, once the servers
        *report* (the session's MCP report) still names as starting leave it room. *also*
        names the ones it connects that its agent's file does not declare."""
        entry = self._by_lease.get(lease) if lease else None
        if entry is not None and lease:
            entry.minted_at.pop(lease, None)
            entry.load.session_up(lease, report, self._wake_place_waiters, also, now=_now())
        self._wake_place_waiters()

    def waits_for_a_web_place(
        self, lease: str | None, report: Any, *, begins: bool = False
    ) -> bool:
        """Whether *lease*'s session, loaded again on its engine as the arriving start, would
        wait there for a place of its web servers (``StartLoad.web_places``). *report* is its
        own MCP report: what it asks for now, the load gives back. *begins*: that load begins
        now, so its servers count as a start's until :meth:`mark_started`."""
        entry = self._by_lease.get(lease) if lease else None
        places = entry.load.web_places(_now(), but=report) if entry is not None else 0
        if begins and entry is not None and lease:
            entry.load.drop(lease)
            entry.load.add(lease, _now())
        return places >= engine_start_load_fabric.WEB_SLOTS

    def close_to_joins(self, pid: int) -> int:
        """Main's :meth:`~kiro_crew.runtime_ownership_leases.RuntimeOwnership.close_to_joins`,
        then a place change: a closed engine does not count toward :func:`engine_ceiling`, so a
        start parked at the ceiling looks again now, not at its next recheck."""
        closed = super().close_to_joins(pid)
        if closed:
            self._wake_place_waiters()
        return closed

    def close_runtimes_to_joins(self, match: Callable[[object], bool]) -> int:
        """Main's ``close_runtimes_to_joins``, then a place change, as :meth:`close_to_joins`."""
        closed = super().close_runtimes_to_joins(match)
        if closed:
            self._wake_place_waiters()
        return closed

    def close_where_skills_were_replaced(self, now: dict[str, FolderId | None]) -> int:
        """Close to joins each engine that read a skill folder which is gone from one of
        *now*'s paths, or replaced; how many closed."""
        stale = {id(e.runtime) for e in self._entries if e.skills.replaced(now)}
        return self.close_runtimes_to_joins(lambda runtime: id(runtime) in stale) if stale else 0

    def note_skill_folders(self, lease: str, now: dict[str, FolderId | None]) -> None:
        """*lease*'s session reads its skills from the folders in *now*."""
        entry = self._by_lease.get(lease)
        if entry is not None:
            entry.skills.note(now)

    def shared_with_others(self, session_key: str) -> OwnedRuntime | None:
        """Main's, or the warm spare *session_key* landed on last: its next start joins it."""
        entry = self._last_for_session.get(session_key)
        if entry is not None and entry.spare_timer is not None and self._alive(entry):
            return entry.runtime
        return super().shared_with_others(session_key)

    def note_unconfirmed_close(self, pid: int, session_key: str, session_id: str) -> None:
        """*session_key*'s ``session/close`` of *session_id* on *pid* went unanswered, or its
        load there was given up: its next start goes back there (:meth:`_pick`)."""
        for entry in self._entries:
            if session_key and _pid_of(entry.runtime) == pid and self._alive(entry):
                # The rows whose close was answered since say nothing any more.
                held = {k: s for k, s in entry.unconfirmed.items() if entry.holds_unconfirmed(k)}
                entry.unconfirmed = {**held, session_key: session_id}

    def resident_engines(self, session_key: str) -> list[OwnedRuntime]:
        """The live runtimes that may still hold *session_key*'s session, after a close they
        did not answer."""
        held = [e for e in self._entries if e.holds_unconfirmed(session_key)]
        return [e.runtime for e in held if self._alive(e)]

    def session_starts(self, session_key: str) -> int:
        """How many starts or live sessions of *session_key* hold a place now, this one
        included. Any thread."""
        held = [k for e in list(self._entries) if self._alive(e) for k in list(e.leases.values())]
        held += [k for founding in list(self._foundings) for k in list(founding.sessions)]
        return held.count(session_key)

    def keys_of_pid(self, pid: int) -> frozenset[str] | None:
        """The sessions with a lease on the live runtime *pid*; None when it is not one of
        this table's. Any thread."""
        entries = [e for e in list(self._entries) if _pid_of(e.runtime) == pid and self._alive(e)]
        if not entries:
            return None
        return frozenset(k for e in entries for k in list(e.leases.values()) if k)

    def goes_back(self, key: Hashable, session_key: str, cap: int) -> bool:
        """Whether :meth:`_pick` sends this start back to one of them now."""
        return any(self._takes_back(e, key, session_key, cap) for e in self._entries)

    def _takes_back(self, entry: _Entry, key: Hashable, session_key: str, cap: int) -> bool:
        from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import same_but_the_list

        return (
            entry.holds_unconfirmed(session_key)
            and len(entry.leases) < cap
            and session_key not in entry.leases.values()
            and self._alive(entry)
            and same_but_the_list(entry.key, key)
        )

    def _wake_place_waiters(self) -> None:
        waiters, self._place_waiters = self._place_waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def _wait_for_a_place(
        self,
        key: Hashable,
        person: bool,
        cap: int,
        clock: Any,
        parked: list[float],
        session_key: str = "",
    ) -> bool:
        """Park while this key's processes of *person*'s class are all starting and the
        budget is spent: a start counts only the engines :meth:`_pick` could give it.

        True when a place event woke it (look again); False to found a process now,
        also after :data:`PLACE_RECHECK_SECS` with no event.
        """
        now = _now()
        open_entries = [
            e
            for e in self._entries
            if e.key == key
            and e.person == person
            and e.has_room(cap)
            and self.heap.admits(e, session_key)
            and self._alive(e)
        ]
        foundings = [f for f in self._foundings if f.key == key and f.person == person]
        if len(open_entries) + len(foundings) < burst_processes():
            return False
        starting = any(e.starting(now) or e.load.connecting(now) for e in open_entries)
        if not starting and not foundings:
            return False
        return await self._park(PLACE_RECHECK_SECS, clock, parked, session_key)

    async def _park(
        self, bound: float, clock: Any, parked: list[float] | None, session_key: str = ""
    ) -> bool:
        """Park until the next place event, at most *bound* seconds; True when woken.

        The one wait for a place. Every way out (woken, at the bound, cancelled,
        raised) drops the waiter and resumes the start's *clock*. *parked*, a start's
        waits inside :meth:`acquire`, takes the wait first, and it is counted once in
        the turn's ``start_place_wait_ms`` (:func:`_note_place_wait`), with a clock or
        without one; ``None`` (no start is queued on the wait) counts nothing.
        *session_key*: whose start waits, for its chat's row (``AgentBudget.waits``).
        """
        from kiro_crew.agent_budget import AGENT_BUDGET

        shown: Any = contextlib.nullcontext()
        if session_key:
            shown = AGENT_BUDGET.waits.note(session_key, start_waits_fabric.ENGINE)
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._place_waiters.append(waiter)
        started = self._pause_start_clock(clock)
        try:
            with cron_wake_fabric.waiting(), shown:
                await asyncio.wait_for(asyncio.shield(waiter), bound)
        except asyncio.TimeoutError:
            return False
        finally:
            if waiter in self._place_waiters:
                self._place_waiters.remove(waiter)
            if parked is not None:
                waited_ms = (time.monotonic() - started) * 1000.0
                parked.append(waited_ms)
                _note_place_wait(waited_ms)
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
        entry.load.drop(lease)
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

    async def wait_for_place_change(self, bound: float = PLACE_RECHECK_SECS) -> None:
        """Return at the next release, start, or launch begun or ended, or after *bound*.

        Only says to look again; what changed is :meth:`join_place_free`'s to answer.
        A pre-warm waits here for a founding permit (``chat_eager_spawn_fabric``), once
        a round: no start is queued on that wait, so it is not start queue time and
        writes no ``queue_wait`` line.
        """
        await self._park(bound, None, None)

    # -- reads --

    def join_place_free(self, **known: str | None) -> bool:
        """Whether a chat start now would join a shared process rather than found one.

        True when a live shared process (placed at a cap above one, open to joins,
        not drained for age, under its start burst) has room, or a launch in flight
        will. Read before a speculative start to decide whether it needs a founding
        permit; :meth:`acquire` still places it. *known*: what the caller knows of its
        start's key, by field name (its harness; its folder, which macOS and Windows key).
        An engine whose key says otherwise is no place for it. None: not known.

        shortcut: answers for every field not in *known*, because the dashboard
        cannot build a runtime key without the ACP layer. A start predicted to join
        that founds after all is still bounded by the runtime spawn admission; build
        the caller's key here if that guard ever proves too loose.
        """
        self._drop_dead()
        now = _now()
        person = _person_start()
        busy = []

        def fits(key: Hashable) -> bool:
            for name, value in known.items():
                keyed = getattr(key, name, None)
                if name == "work_dir":  # empty where the key holds no folder
                    keyed = keyed or None
                if None not in (keyed, value) and keyed != value:
                    return False
            return True

        for entry in self._entries:
            if fits(entry.key) and self._open_to(entry, person, now):
                if person and entry.running_turns() >= BUSY_TURNS:
                    busy.append(entry)
                    continue
                return True
        if any(not self._person_may_found(entry.key) for entry in busy):
            return True  # :meth:`_pick` joins the least busy one
        return any(
            f.cap > 1 and fits(f.key) and f.person == person and f.takes_start(f.cap)
            for f in self._foundings
        )

    def _open_to(self, entry: _Entry, person: bool, now: float) -> bool:
        """Whether shared *entry* has room for a start of this class now, turns aside."""
        return (
            entry.cap > 1
            and entry.person == person
            and entry.key is not entry.runtime
            and entry.has_room(entry.cap)
            and self.heap.admits(entry)
            and self._alive(entry)
            and not self._drained_for_age(entry)
            and entry.takes_start(now)
        )

    def keys_with_room(self) -> list[Hashable]:
        """The keys of the shared engines that take a start now, oldest first: for a start
        that could be placed under more than one key (``acp.kas_deferral_share_fabric``).
        One still connecting its chats' MCP servers past the bound is not among them, nor
        one too busy for a person's chat."""
        now, person = _now(), _person_start()
        with engine_start_load_fabric.arriving(engine_start_load_fabric.arriving_servers() or 1):
            return [
                entry.key
                for entry in self._entries
                if self._open_to(entry, person, now)
                and not (person and entry.running_turns() >= BUSY_TURNS)
            ]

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
        and releases before the holder's next turn would need the room. Nor is it a start
        in flight: :data:`START_BURST` guards the engine's thread while a chat connects its
        MCP servers, and a background session has none (``person_background`` opens it with
        ``mcp_servers=[]``).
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
        return self._mint(entry, session_key, cap=entry.cap, joined=True, starting=False)

    def lease_keys_on_runtime(self, runtime: object) -> list[Hashable]:
        """The key of each live entry holding a lease on this runtime OBJECT.

        By identity, as :meth:`leases_on_runtime`. A process chat runtime sharing
        placed answers its ``ChatRuntimeKey``, one only a registration lease names
        answers the runtime itself, and one no live lease names answers ``[]``. The
        mid-session MCP sign-in reads it (``acp.kas_mcp_lazy_sign_in_fabric``): every
        lease's trust scope is what may share that process's sign-in.
        """
        return [
            entry.key
            for entry in list(self._entries)
            if entry.runtime is runtime and entry.leases and self._alive(entry)
        ]

    def web_places_beside(self, runtime: object, session_key: str) -> int:
        """How many of KAS's places for web servers the chats on this runtime OBJECT ask for
        (``StartLoad.web_places``), *session_key*'s own start left out
        (``acp.start_steps_fabric``)."""
        return sum(
            entry.load.web_places(
                _now(), beside=[k for k, s in entry.leases.items() if s == session_key]
            )
            for entry in self._entries
            if entry.runtime is runtime
        )

    # -- internals --

    def _forget_entry(self, entry: _Entry) -> None:  # type: ignore[override]  # the fabric's entry
        """Main's, and the watches of its starts end: a dead engine sends no frame that would."""
        for lease in list(entry.load.starts):
            entry.load.drop(lease)
        super()._forget_entry(entry)

    def _pick(
        self,
        key: Hashable,
        *,
        cap: int,
        session_key: str,
        person: bool = False,
        spread: bool = True,
    ) -> _Entry | None:
        """*spread* False: a step joins the engine with the fewest, as past the spread ceiling.

        Nothing here awaits, and :meth:`_mint` follows without one, so the turns and leases
        read are the ones the choice is made on.
        """
        for entry in self._entries:
            # Still resident there, so KAS refuses its prompt from any other engine: back
            # to it whatever closed it, its burst, its age, its class or its list of
            # up-front tools.
            if self._takes_back(entry, key, session_key, cap):
                return entry
        now = _now()
        sticky = self._last_for_session.get(session_key)
        if (
            sticky is not None
            and any(e is sticky for e in self._entries)
            and sticky.key == key
            and sticky.person == person
            and sticky.admits(session_key, cap=cap)
            and self.heap.admits(sticky, session_key)
            and self._alive(sticky)
            and not self._drained_for_age(sticky)
            # Chats that left it together come back together: past its burst they spread.
            and sticky.takes_start(now)
        ):
            return sticky
        open_entries = []
        bursting = []
        busy = []
        for entry in self._entries:
            if (
                entry.key == key
                and entry.person == person
                and entry.admits(session_key, cap=cap)
                and self.heap.admits(entry, session_key)
                and self._alive(entry)
            ):
                if self._drained_for_age(entry):
                    continue
                if not entry.takes_start(now):
                    bursting.append(entry)
                    continue
                if not runtime_spread.is_busy_key(session_key):
                    if person and entry.running_turns() >= BUSY_TURNS:
                        busy.append(entry)
                        continue
                    return entry
                open_entries.append(entry)
        if busy and not self._person_may_found(key):
            # No engine may be opened for it: a busy one is slower, never a refusal or a wait.
            return min(busy, key=lambda e: (e.running_turns(), len(e.leases)))
        if not open_entries:
            # Every engine is mid-burst: found another only below the host's ceiling.
            # At it, a person's start joins the engine holding the fewest sessions;
            # any other start waits for a place (:meth:`acquire`).
            if bursting and person and self._at_ceiling(key, person):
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

    def _person_may_found(self, key: Hashable) -> bool:
        """Whether a person's start may open one more engine of *key* because the open ones
        are busy (:data:`BUSY_TURNS`): below :func:`engine_ceiling`, below the processes a
        burst spreads over (past them :meth:`_wait_for_a_place` could park it), and while
        :data:`ENGINE_COST_MB` fits the agent budget's room. With no engine to join it is
        not asked: :meth:`_price_founding` never holds a person's start."""
        from kiro_crew.agent_budget import AGENT_BUDGET

        if self._at_ceiling(key, True) or self._engines(key, True) >= burst_processes():
            return False
        room = AGENT_BUDGET.founding_room_mb()
        return room is None or room >= ENGINE_COST_MB

    def _price_founding(
        self,
        key: Hashable,
        person: bool,
        held: float | None,
        budget: Any,
        overdue: bool = False,
        *,
        session_key: str = "",
        cap: int,
    ) -> tuple[bool, tuple[float, float] | None, float | None]:
        """(Whether one more founding fits the agent budget's room, its charge, the room).

        A founding costs :data:`ENGINE_COST_MB` of the one room session claims draw on
        (``AgentBudget.founding_room_mb``), across every key and class, beside
        :func:`engine_ceiling`; the budget keeps it charged for ``WARM_SECS``. A person's
        start is never held and is still charged. While the room is short, a key and class
        with no engine a start could join founds one (:meth:`_joinable`: a slot-holding start
        held behind full engines would keep the room short itself),
        but at most one such floor founding host-wide per budget reading; the rest look
        again at the next. A message cron run's start may be that floor founding even when its
        key has engines with room. Below main's danger line there is no
        such founding (``AgentBudget.floor_lost``) until the start is *overdue*, and of those
        :data:`OVERDUE_FOUNDINGS` go at one reading; a cron run someone asked for now keeps
        it. No reading, or the budget off, holds nothing and records nothing;
        a registration lease, keyed by its running runtime, founds nothing.
        """
        if isinstance(key, OwnedRuntime):
            return True, None, None
        room = budget.founding_room_mb()
        short = room is not None and room < ENGINE_COST_MB
        # No reading: the gateway-wide ceiling is what the room is there.
        short = short or (budget.unread_host and self._at_ceiling(key, person))
        if short and not person:
            # Keys grow with agents, workspaces, models and unique-key starts.
            lost = budget.floor_lost and not cron_wake_fabric.asked_for()
            spent = self._floor_at == budget.reading_at or lost
            joinable = (
                self._joinable(key, person, session_key, cap) and not cron_wake_fabric.running()
            )
            if joinable or (not self._overdue_goes(budget.reading_at) if overdue else spent):
                return False, None, room
            self._floor_at = budget.reading_at
        kind = ("person" if person else "bound" if overdue else "floor") if short else "priced"
        outcome = ("released_" if held is not None else "") + kind
        self._log_founding(outcome, key, person, room)
        return True, None if room is None else budget.note_founding(ENGINE_COST_MB), room

    def _joinable(self, key: Hashable, person: bool, session_key: str, cap: int) -> bool:
        """Whether an engine of *key* and class would take *session_key*'s start at *cap*
        (:meth:`_Entry.admits`, and room in its heap), or one is launching and not stuck. An engine that
        already holds this session is no place for it, as in :meth:`_pick`."""
        return any(
            f.key == key and f.person == person and not f.stuck for f in self._foundings
        ) or any(
            e.key == key
            and e.person == person
            and e.admits(session_key, cap=cap)
            and self.heap.admits(e, session_key)
            for e in self._entries
        )

    def _at_ceiling(self, key: Hashable, person: bool) -> bool:
        """Whether the host's engine ceiling is reached: by the engines of *key* and class, or
        by the whole gateway's on a host whose free memory is never read (macOS), where a
        founding is charged to nothing and every key would found up to the ceiling again."""
        from kiro_crew.agent_budget import AGENT_BUDGET

        ceiling = engine_ceiling()
        if AGENT_BUDGET.unread_host and not isinstance(key, OwnedRuntime):
            return sum(1 for e in self._entries if not e.closed) + len(self._foundings) >= ceiling
        return self._engines(key, person) >= ceiling

    def _floor_past_ceiling(self, key: Hashable, person: bool, session_key: str, cap: int) -> bool:
        """Whether a background start at the gateway-wide ceiling of a host with no reading
        may still found: its key has no engine it could join, and :meth:`_price_founding`
        then paces it, one a reading. Parked instead, it could wait for good on engines
        whose holders wait for it."""
        from kiro_crew.agent_budget import AGENT_BUDGET

        return AGENT_BUDGET.unread_host and not self._joinable(key, person, session_key, cap)

    def _overdue_goes(self, reading: float) -> bool:
        """Whether one more *overdue* start may found at *reading*, counting it."""
        at, count = self._overdue_at
        count = count if at == reading else 0
        if count >= self.OVERDUE_FOUNDINGS:
            return False
        self._overdue_at = (reading, count + 1)
        return True

    @staticmethod
    def _log_founding(outcome: str, key: Hashable, person: bool, room: float | None) -> None:
        """One INFO line per founding decision; the key only as a digest (it holds paths, env)."""
        digest = hashlib.sha256(repr(key).encode()).hexdigest()[:10]
        cls = "person" if person else "background"
        after = None if room is None or outcome in ("held", "joined") else room - ENGINE_COST_MB
        logger.info(
            "founding=%s key=%s class=%s room_mb=%s after_mb=%s", outcome, digest, cls, room, after
        )

    def _engines(self, key: Hashable, person: bool) -> int:
        """Live engines of *key* and class open to joins, launches in flight included."""
        return sum(
            1 for e in self._entries if e.key == key and e.person == person and not e.closed
        ) + sum(1 for f in self._foundings if f.key == key and f.person == person)

    def _drained_for_age(self, entry: _Entry) -> bool:
        """Close *entry* to joins once its process is past its age ceiling.

        A shared process is recycled by draining, never by a kill that takes its
        co-tenants down: past ``max_age_secs`` it keeps its holders, takes no new
        lease, and dies with the last of them. ``_stale_by_age`` is cheap and does
        no I/O, so it is safe here. RSS is the watchdog's (``rss_limit_for``). The close
        is a place change, as every close to joins is (:meth:`close_to_joins`).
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
        self._wake_place_waiters()
        return True

    def _drop_dead(self) -> None:
        for entry in list(self._entries):
            if not self._alive(entry):
                orphaned = entry.session_keys()
                self._forget_entry(entry)
                self._wake_place_waiters()  # an engine ended: a held founding looks again
                # One whose close went unanswered may still be loaded there too.
                resident = [k for k in entry.unconfirmed if entry.holds_unconfirmed(k)]
                self._reap_dead(entry.runtime, [*orphaned, *resident])
                if orphaned:
                    logger.warning(
                        "runtime_ownership outcome=dead_runtime_dropped pid=%s sessions=%d",
                        _pid_of(entry.runtime),
                        len(orphaned),
                    )

    def end_stuck(self, runtime: OwnedRuntime) -> None:
        """End *runtime*, just declared dead because its engine answers nothing
        (``acp.engine_stuck_fabric``), now rather than at the next placement."""
        held = any(e.runtime is runtime for e in self._entries)
        self._drop_dead()
        if not held:
            self._reap_dead(runtime, [])

    def _reap_dead(self, runtime: OwnedRuntime, session_keys: list[str]) -> None:
        """Kill and reap a runtime declared dead whose process still runs.

        A runtime is declared dead on a stalled stdin write with its process
        unreaped. Forgetting its entry drops every lease, so no last release hands
        it back for teardown, and the live engine kept owning its sessions: a new
        engine that loaded one had its prompts refused ("loaded in another program").
        Each of *session_keys* waits for this reap before it is placed again
        (:meth:`_await_reap`), whoever's start found the runtime dead
        (``cpu_lane.outliving_task``). Needs a running loop; without one nothing is done.
        """
        from kiro_crew.cpu_lane import outliving_task

        process = getattr(runtime, "_process", None)
        kill = getattr(runtime, "kill", None)
        if process is None or getattr(process, "returncode", 0) is not None or kill is None:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        task = outliving_task(self._reap(runtime, process))
        self._reaps.add(task)
        for session_key in session_keys:
            self._reaping.setdefault(session_key, set()).add(task)

        def _done(finished: asyncio.Task[None]) -> None:
            self._reaps.discard(finished)
            for session_key in session_keys:
                reaps = self._reaping.get(session_key, set())
                reaps.discard(finished)
                if not reaps:
                    self._reaping.pop(session_key, None)

        task.add_done_callback(_done)

    @staticmethod
    async def _reap(runtime: OwnedRuntime, process: Any) -> None:
        """Kill *runtime* until its process exits, bounded by :data:`REAP_BOUND_SECS`.

        The kill passes the ownership gate like any other; a tenant still on the
        process refuses it, so it is asked again each second until the tenant leaves
        or the bound runs out.
        """
        deadline = _now() + REAP_BOUND_SECS
        # Asked once even of a process that exited meanwhile: the kill also releases what
        # the runtime held for it.
        while _now() < deadline:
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
        """Wait for the reap of every dead runtime *session_key* was on, if one runs."""
        reaps = {task for task in self._reaping.get(session_key, ()) if not task.done()}
        if not reaps:
            return
        with cron_wake_fabric.waiting():
            _ended, left = await asyncio.wait(reaps, timeout=REAP_BOUND_SECS)
        if left:  # placement goes on
            logger.debug("runtime_ownership: reap wait ended without a reap")


#: The gateway's one runtime ownership table. A module-level singleton because
#: the ownership question is global: a kill gate can only refuse on behalf of a
#: lease that was taken in the same registry it consults.
