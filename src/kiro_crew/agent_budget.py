"""One active-work budget for every agent turn the gateway runs.

A chat turn, a cron run, a worker's turn, a task step, a ``_bg`` job and a Kiro
Crew sub-agent all hold a SLOT while they run, from one process-wide :data:`AGENT_BUDGET`. Past its limit,
work waits in line, and it waits BEFORE its session is claimed or created
(``SessionManager.get_or_create`` acquires first), so queued work holds no
process, no session and no MCP server.

How many slots: no setting, and no fixed ceiling. The limit is the slots held now
plus the slots the memory the host can still give buys
(``subagent._available_memory_gb``: the host reading clamped to the tightest
cgroup, less :data:`RESERVE_MB`, over the measured cost of one more active
session), fixed when it is read and re-read every :data:`LIMIT_TTL_SECS`; a
non-empty line re-reads it on that age too and admits whoever the new limit fits,
so a full budget whose holders all wait on their own queued work moves once memory
frees. At or below main's danger line (:meth:`AgentBudget._limit_for`,
:mod:`kiro_crew.fabric_engine_capacity`) agent work gets neither the floor nor any room
past the slots held at the reading. The free memory already excludes what the running
sessions use, so the slots they hold are added back, not counted twice. Measured on the
Runtime Fabric box (KAS 0.66.117, gateway on): 64 workflow steps at once on shared engines held
about 127 MB each, so :data:`SESSION_COST_MB` is 128. The limit never falls below
:data:`MIN_SLOTS` and never rises past the slots the whole machine buys
(:func:`machine_slots`: physical memory, or the lowest cgroup limit agents run under
when that is lower, less :data:`RESERVE_MB`, over the same cost). That ceiling is what keeps
a slot that is held but whose session has not yet taken its memory from being
counted again as free at the next read: whatever the readings say, the line never
admits more turns than the machine holds. On macOS the available reading is not
used, whatever the gateway's backend and whether ``limits_off.HOST_MEMORY`` is
lifted: it read a Mac with memory to spare as nearly full and held this line at four
slots, and it counts a running session's resident pages as still available, so it
cannot be added to the slots held. The width there is :func:`machine_slots` alone;
on a Claude or Codex gateway main's own guards (the spawn floor, the kernel pressure
hold) still read it.
A reading that could not be taken (no probe on this platform, a failed read,
:data:`NOT_READ`) is not a low one: while ``HOST_MEMORY`` is lifted the width is
then :func:`machine_slots`, and with no machine reading either there is no width
limit (the order, the overdraft, the throttle hold and the learned cap still
apply). While ``HOST_MEMORY`` is in force an unread host holds the line at its
floor, as it always has. A measured reading, however low, sizes it.

A slot belongs to a session KEY, and a key holds at most one however often it
is claimed, so a second claim on a busy chat costs nothing extra.

What a held slot weighs. A slot is one :data:`SESSION_COST_MB` session, except a
LEAN one: a claim whose session's record carries only Crew's minimum of MCP
servers (``worker_mcp_selection.record_price`` is ``PRICE_LEAN``: a
``kirocrew-worker`` bound to a work item, on KAS, no server named or granted), while
its engine shares chats NOW
(``worker_mcp_selection.engine_shares_now``: chat sharing on and the last KAS start
having found an engine that shares chats, read from memory each time the claim is
weighed, so a claim queued before that answer exists is granted lean once it does)
weighs
:data:`LEAN_SESSION_COST_MB` over :data:`SESSION_COST_MB` of a slot. ``in_use`` is
the sum of the held weights, and a claim is admitted while ``in_use`` plus its own
weight fits the limit, read exactly as above, so a lean holder takes its own price
from the free reading and from the machine ceiling. With no lean holder every
decision is the one a whole-slot count makes. A person's claim is never lean, and
where no free reading stands behind the ceiling (the macOS branch, and an unread
reading while ``HOST_MEMORY`` is lifted) a lean claim weighs one slot: the lean
price was measured on Linux. A lean claim takes the lean price only while it fits
under ``min(machine ceiling, slots held at the reading + free - PERSON_BURST_SLOTS)``,
so lean workers leave :data:`PERSON_BURST_SLOTS` of free memory above the reserve to
non-lean turns; past that line the same claim weighs one slot and is decided exactly
as a non-lean claim, so it is never refused what a whole slot would be given (on a
machine whose free reading never holds the burst, every decision is a whole-slot
one). A slot's weight is fixed when it is granted and given back as granted. Not
covered: a person's burst larger than the measured one, and non-lean memory that
arrives after admission (a per-chat server copy started at its first call). The
weight is read at each claim, from the record:
after a grant is dropped the record reads lean again while the granted server's
per-chat copy can live until the session closes; the free reading sees that memory.

Who waits for whom (no nested deadlock). Work recorded under a parent
(:meth:`AgentBudget.note_parent`: a sub-agent under its chat, a task step under
its run) is that parent's CHILD; nothing else is. A parent lends each slot it holds to one child at a time:
that child is admitted at once and adds nothing, and further children take slots
of their own, in line at child priority. A borrower lends on its borrowed slot to
one child of its own, so a chain of any depth always has a link running. A borrower
whose lender ends first takes the borrowed slot as its own, over the limit if need
be, until it ends. So every parent always has one child
running, and a parent waiting on its children cannot starve them. A KAS engine's own
sub-agents and a KAS workflow's steps run inside their parent's turn and slot.
A Crew workflow run takes one slot at start (under :func:`workflow_run_key`), as
the child of the session that launched it. Its first step borrows that slot and
each further step takes its own, in line as the run's child.

Order: a person's work (``StartPriority.FOREGROUND``) first, then a conductor's
own turns, then a person's own sub-agents (:func:`person_child`), then the sub-agents of
any other parent that holds a slot, then other
children, then background work (a dispatched worker's turns among
it), first come first served within each, except that among workers the
conductor whose workers hold the fewest slots goes first (``turn_class``). A person is never kept
waiting by a full budget: up to :data:`PERSON_OVERDRAFT` of a person's turns run
past the limit, borrowing a slot nobody gives up, so nothing running is
interrupted. Background work that has waited :data:`BACKGROUND_PROMOTE_SECS` moves
up to the children's class, so a steady stream of children cannot starve it; it
stays behind the sub-agents of running parents, whose stream ends with those turns. A
person's own sub-agents are agent work like any child: the
learned cap and a throttle hold them, they never overdraw, and the first borrows
its parent's slot as any child does. A message cron run is background work whose first
seats a full budget does not hold (:func:`kiro_crew.cron_wake_fabric.take_seat`).

Throttles, one set per sign-in and harness (``fabric_engine_capacity.ThrottleKey``), so
an account's throttle holds and clears only its own work. A per-account rate throttle
teaches a cap on that account's agent turns (children and background work) that run at
once (:mod:`kiro_crew.learned_throttle_cap`); past
it agent work waits in this line, holding no session. Until the first such throttle
there is no cap. The cap counts only agent turns that may have a model call in
flight: a turn asleep before its own retry (:meth:`AgentBudget.off_cap`) and a turn
whose every open tool call has been parkable for :data:`PARK_SECS`
(:meth:`AgentBudget.note_in_tool`, reported by its session handle) keep their slot
and stop counting, one state per held turn moved by one function. Any other
throttle is the service's and holds new agent turns of every account on its harness for
:data:`THROTTLE_HOLD_SECS`, or for the server's retry-after when it sent one. A
person's turns and a conductor's own are never held by either.
The budget runs only with the runtime fabric on; it has no switch of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib as _importlib
import itertools
import logging
import math
import sys as _sys
import threading
import time
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable

from kiro_crew import _facade_mirror, cron_wake_fabric, gateway_rest_fabric
from kiro_crew.agent_budget_price import (
    LEAN_WEIGHT,
    OWN_ENGINE_WEIGHT,
    SESSION_COST_MB,
    _engine,
    _MainPrice,
    _priced,
)
from kiro_crew.agent_budget_records import _Held, _Waiter
from kiro_crew.fabric_engine_capacity import (
    _WHOLE_ROOM,
    ANYONE,
    LIMIT_TTL_SECS,
    LOW_HOLD_SECS,
    MIN_SLOTS,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    PRIORITY_PERSON_CHILD,
    PRIORITY_RUNNING_CHILD,
    READING_WAIT_SECS,
    STALE_SECS,
    EngineCapacity,
    ThrottleKey,
    ThrottleLine,
    _is_agent,
)
from kiro_crew.messaging.link import canonical_key
from kiro_crew.start_waits_fabric import StartWaits, bounded, budget_wait

if TYPE_CHECKING:
    from kiro_crew.agent_budget_price import (  # noqa: F401
        ENGINE_COST_MB,
        EVERY_SERVER_WEIGHT,
        LEAN_SESSION_COST_MB,
        SERVER_COST_MB,
        OwnEngine,
        lean_weight,
        main_price,
        shared_session_price_gb,
    )
    from kiro_crew.fabric_engine_capacity import (  # noqa: F401
        _MAX_STATES,
        _NEVER,
        PARK_SECS,
        PERSON_PAUSE_SECS,
        PERSON_THROTTLE_DELAY_SECS,
        RETRY_AFTER_HOLD_MAX_SECS,
        RETURN_HOLD_MAX_SECS,
        THROTTLE_HOLD_SECS,
        ThrottleState,
        _read_available_mb,
        _read_critical_mb,
        _same_account,
    )

logger = logging.getLogger(__name__)

#: The largest person burst measured, in whole slots: a 32 GB host run, the
#: probe set at the 200 step (three new chats with every server, an MCP call, a
#: browser read) raised the working set 4312 MB within about 30 s; 34 slots are
#: 4352 MB. Lean claims leave this much of the free reading to non-lean turns.
PERSON_BURST_SLOTS = 34
#: Memory kept free for the gateway, the engines' own baseline and the host.
RESERVE_MB = 2048
#: How long a grant or an engine founding stays charged against the readings after it:
#: until then its memory may not be resident, and a reading would count it free again
#: (width is rebuilt as in use plus free). The spawn gate's own settle window
#: (``subagent_parts.run_limits._SETTLE_AFTER_SECS``, two reaper sweeps; pinned equal by
#: a test), well past what the samples need: a KAS engine is ~510 MB 15 s after launch,
#: and a lean session's own memory is resident once its start ends (seconds). A literal
#: for the reason :data:`PARK_SECS` gives.
WARM_SECS = 120.0
#: Shortest gap between two limit re-reads a waiting line schedules.
_RECHECK_MIN_SECS = 1.0
#: Bound on remembered parent links; the oldest goes first.
_MAX_PARENTS = 8192
#: A person's turns that may run past a full budget at once. Eight sessions of
#: :data:`SESSION_COST_MB` are inside :data:`RESERVE_MB`; eight engines of their own are 3 GB,
#: which the next readings carry at that price (:meth:`AgentBudget._grant`).
PERSON_OVERDRAFT = 8
#: How long background work waits before it is served as a child's.
BACKGROUND_PROMOTE_SECS = 120.0
#: The shortest gap between two "waiting" lines the re-check writes while the line waits.
WAIT_LOG_SECS = 60.0


def free_slots_for(available_gb: float) -> int:
    """Slots *available_gb* of free memory buys (``<= 0``: unreadable, none)."""
    if available_gb <= 0:
        return 0
    return max(0, int((available_gb * 1024 - RESERVE_MB) // SESSION_COST_MB))


#: What :func:`_read_free` answers when the available reading could not be taken.
NOT_READ = -1


def _read_free() -> int:
    """Slots free memory buys, or :data:`NOT_READ` when the reading could not be taken.

    ``subagent._available_memory_gb`` answers ``-1.0`` for no reading (no probe on
    this platform, a failed host read, no cgroup limit to fall back on); a measured
    reading, however low, is ``>= 0``. While ``limits_off.HOST_MEMORY`` is lifted it
    is asked with ``measured_only``, so a cgroup level whose usage cannot be read is
    left out instead of counted as zero headroom; with the guards on it is asked as
    before, and that level holds the line at its floor.
    """
    from kiro_crew import limits_off
    from kiro_crew.subagent import _available_memory_gb

    measured_only = limits_off.gateway_lifted(limits_off.HOST_MEMORY)
    try:
        available_gb = float(_available_memory_gb(measured_only=measured_only))
    except Exception:  # noqa: BLE001 - a reader that raised took no reading
        return NOT_READ
    return NOT_READ if available_gb < 0 else free_slots_for(available_gb)


def machine_slots(total_mb: int) -> int:
    """Slots a machine of *total_mb* buys whole (``<= 0``: unreadable, none)."""
    if total_mb <= 0:
        return 0
    return max(0, (total_mb - RESERVE_MB) // SESSION_COST_MB)


def _read_machine() -> int:
    """:func:`machine_slots` of physical memory, or of the lowest cgroup limit that bounds
    agents when lower: the levels the free reading reads, never a cap on the gateway alone."""
    from kiro_crew import platform_compat
    from kiro_crew.subagent import CGROUP_SCOPE_AGENTS, _container_cgroup_reading

    try:
        total_mb = int(platform_compat.host_total_mib())
        limit_bytes = None
        if platform_compat.IS_LINUX:
            limit_bytes = _container_cgroup_reading(scope=CGROUP_SCOPE_AGENTS)[0]
        if limit_bytes is not None and limit_bytes > 0:
            limit_mb = limit_bytes // (1024 * 1024)
            total_mb = min(total_mb, limit_mb) if total_mb > 0 else limit_mb
        return machine_slots(total_mb)
    except Exception:  # noqa: BLE001 - an unreadable machine sets no ceiling
        return 0


def _memory_lifted() -> bool:
    """Whether ``limits_off.HOST_MEMORY`` is lifted: the default on a shared engine."""
    from kiro_crew import limits_off

    return limits_off.gateway_lifted(limits_off.HOST_MEMORY)


class AgentBudget(ThrottleLine):
    """The slots, the line, and who holds what. One per gateway process."""

    def __init__(
        self,
        read_free: Callable[[], int] = _read_free,
        floor: int = MIN_SLOTS,
        clock: Callable[[], float] = time.monotonic,
        cap_enabled: Callable[[], bool] | None = None,
        read_machine: Callable[[], int] = _read_machine,
        memory_lifted: Callable[[], bool] = _memory_lifted,
        engine_shares: Callable[[], bool] | None = None,
        capacity: EngineCapacity | None = None,
        read_off_loop: bool = False,
    ) -> None:
        #: The background floor and the throttles; one with no danger line when not given.
        self.capacity = capacity or EngineCapacity(read_critical_mb=lambda: 0.0)
        #: Whether the readers walk host files, so a loop never runs them (:meth:`limit`).
        self._read_off_loop = read_off_loop
        self._refreshing: asyncio.Task[None] | None = None
        self._read_free = read_free
        self._read_machine = read_machine
        #: Whether a lean claim's engine shares chats now
        #: (``worker_mcp_selection.engine_shares_now`` when not given).
        self._engine_shares = engine_shares
        #: Its answer for the pass of the line being weighed (:meth:`_read_shares`).
        self._shares_now = False
        self._memory_lifted = memory_lifted
        #: The held slots' weights, overdraft aside (:attr:`in_use`), kept as a sum: the line
        #: reads it for every waiter it walks, and a sum over thousands of holders
        #: per waiter blocked the loop for minutes at 2000 held and 2000 waiting.
        self._in_use: float = 0
        self._clock = clock
        self._init_throttles(cap_enabled)
        self._floor = floor
        self._limit: float | None = None
        self._limit_at = 0.0
        #: The free slots the last reading found (:data:`NOT_READ` when it took none),
        #: kept only for :meth:`report`.
        self._free_read = NOT_READ
        #: Whether the last reading was a free reading: only then may a claim weigh
        #: less than one slot (module doc).
        self._lean_priced = False
        #: The machine's slots at the reading (0: unknown); a claim above it and the floor holds nobody.
        self._machine = 0
        #: The slots held at a reading below main's danger line, which background claims
        #: stay within until the next one; ``None`` above it (:meth:`_limit_for`).
        self._low_line: float | None = None
        #: The line under which a lean claim takes the lean price, set at the reading.
        self._lean_limit = 0.0
        #: Held keys weighing less than a slot, kept as a count.
        self._lean_held = 0
        self._held: dict[str, _Held] = {}
        self._parents: dict[str, str] = {}
        #: parent key -> the child keys borrowing its slots now (at most its slots).
        self._lent: dict[str, set[str]] = {}
        #: Keys whose holder gave its claim back early and still owes its one release.
        self._given_back: set[str] = set()
        self._waiters: list[_Waiter] = []
        self._seq = itertools.count()
        self._recheck_handle: asyncio.TimerHandle | None = None
        #: What each waiting start waits for (:mod:`kiro_crew.start_waits_fabric`).
        self.waits = StartWaits()
        #: Keys holding or waiting for a slot as a person's turn.
        self._person_keys: set[str] = set()
        #: Keys holding or waiting for a slot as a person's own sub-agent
        #: (``PRIORITY_PERSON_CHILD``, the class its spawn latched): their held returns
        #: go first among held returns (:meth:`takes_return`).
        self._person_children: set[str] = set()
        #: key -> the share (owning conductor) a held slot counts against.
        self._share_of: dict[str, str] = {}
        self._next_wait_log = float("-inf")
        #: key -> (when, MB) of each slot granted in the last :data:`WARM_SECS`, and the
        #: same for each engine founding (:meth:`note_founding`), on ``time.monotonic``.
        self._warm: dict[str, tuple[float, float]] = {}
        self._warm_founds: list[tuple[float, float]] = []

    # -- reads --

    @property
    def enabled(self) -> bool:
        from kiro_crew.edition_locks import runtime_fabric_on

        return runtime_fabric_on()

    @property
    def in_use(self) -> float:
        """The sum of the held slots' weights, overdraft aside."""
        return self._in_use

    @property
    def busy(self) -> bool:
        """Whether a turn holds a claim now, one that is still being prepared included."""
        return bool(self._held)

    @property
    def lean_held(self) -> int:
        """Held keys weighing less than a slot."""
        return self._lean_held

    @property
    def overdrawn(self) -> int:
        return sum(1 for held in self._held.values() if held.overdraft)

    def holds(self, key: str) -> bool:
        return canonical_key(key) in self._held

    def is_person(self, key: str) -> bool:
        """Whether *key* holds or waits for its slot as a person's turn."""
        return canonical_key(key) in self._person_keys

    def founding_room_mb(self) -> float | None:
        """The live room an engine founding may take, in MB: the width less what is held
        (``None`` while off or with no free reading). Session claims and foundings draw on
        this one room: a founding narrows the width (:meth:`note_founding`). A due reading is
        taken first, also where it finds no memory: foundings there are paced by it."""
        if not self.enabled or self._limit is None:
            return None
        width = self.limit()
        if self._free_read < 0:
            return None
        room = (width - self.in_use) * SESSION_COST_MB
        return room if self._low_line is None else min(0.0, room)

    @property
    def unread_host(self) -> bool:
        """Whether the budget runs on a host whose free memory its last reading could not
        take (macOS always), so no founding is charged to a room."""
        return self.enabled and self._limit is not None and self._free_read < 0

    @property
    def floor_lost(self) -> bool:
        """Whether the last reading was below main's danger line: background work has no
        floor then, so no start of its own founds an engine."""
        return self._low_line is not None

    @property
    def kept_limit(self) -> float:
        """The width at the last reading; nothing is read."""
        return self._limit or 0.0

    @property
    def reading_at(self) -> float:
        """When the kept reading was taken (``time.monotonic``)."""
        return self._limit_at

    def reading_due_in(self) -> float:
        """Seconds until :meth:`limit` takes its next reading, at least :data:`_RECHECK_MIN_SECS`."""
        age = time.monotonic() - self._limit_at
        return max(_RECHECK_MIN_SECS, LIMIT_TTL_SECS - age + _RECHECK_MIN_SECS)

    def note_founding(self, mb: float) -> tuple[float, float] | None:
        """Charge an engine founding of *mb* to the room (only asked while it reads one,
        ``founding_room_mb`` not ``None``); the record undoes it."""
        record = (time.monotonic(), float(mb))
        self._warm_founds.append(record)
        self._narrow(mb)
        return record

    def drop_founding(self, record: tuple[float, float] | None) -> None:
        """Undo :meth:`note_founding` for a launch that published nothing."""
        if record in self._warm_founds:
            self._warm_founds.remove(record)
            if record[0] >= self._limit_at:  # else the reading it narrowed is gone
                self._narrow(-record[1])
                self._wake()

    def _narrow(self, mb: float) -> None:
        """Take *mb* off the kept width and lean line until the next reading."""
        if self._limit is not None and self._free_read >= 0:
            # Below the floor too: the next reading restores it, and the floor would
            # otherwise found an engine per call on a host with no room.
            self._limit -= mb / SESSION_COST_MB
            self._lean_limit -= mb / SESSION_COST_MB

    def _less_warm(self, free: int, now: float) -> int:
        """*free* slots less what was granted or founded in the last :data:`WARM_SECS`."""
        for key, (at, _mb) in list(self._warm.items()):
            if now - at >= WARM_SECS:
                del self._warm[key]
        self._warm_founds = [r for r in self._warm_founds if now - r[0] < WARM_SECS]
        warm = sum(mb for _at, mb in self._warm.values()) + sum(mb for _at, mb in self._warm_founds)
        return max(0, int((free * SESSION_COST_MB - warm) // SESSION_COST_MB))

    @property
    def waiting(self) -> int:
        """How many sessions wait in the line, each once however many claims it has there."""
        return len({waiter.key for waiter in self._waiters})

    def state(self) -> dict[str, Any]:
        """A snapshot for status reads: counts only, never a key."""
        return {
            "limit": self._limit,
            "in_use": self.in_use,
            "active_keys": len(self._held),
            "waiting": self.waiting,
            "lean_held": self._lean_held,
            "overdrawn": sum(1 for held in list(self._held.values()) if held.overdraft),
            "enabled": self.enabled,
            "throttle_held": self.throttle_held(),
            "learned_cap": self.learned_cap,
        }

    def report(self, now: float | None = None) -> dict[str, Any]:
        """:meth:`state` plus the last reading's figures and its age: the one central report.

        Built from what the last :meth:`limit` left, so it reads no host file and any
        thread may build it; only the loop's own reads refresh it. ``read_age_s`` is
        ``None`` until a reading exists (*now* is ``time.monotonic``, the clock
        :meth:`limit` stamps). ``free_mb``: what agent starts may still use above
        :data:`RESERVE_MB` at that reading, in whole slots (not available memory), or ``None``.
        ``lean_line``: the line under which a lean claim takes the lean price.
        ``lean_room``: lean claims the grant path admits at once now (:meth:`_fit_now`),
        ``None`` while a learned cap is on; ``lean_priced`` is false where a lean claim
        weighs a whole slot (no free reading, or no lean claim has yet found an engine that
        shares chats). ``held_by``: the first hold the rule meets past the room, not the
        only one (``throttle``, ``width``), ``None`` while room is left; ``learned_cap``
        says only that a cap is on.
        Counts only, never a key.
        """
        snap = self.state()
        read = self._limit is not None
        free = self._free_read
        room, held_by = self._fit_now(10**9) if read else (None, None)
        if room and held_by == "width":
            held_by = None  # room left: only the unbounded ask passed the width
        at = time.monotonic() if now is None else now
        snap.update(
            read_age_s=round(max(0.0, at - self._limit_at), 1) if read else None,
            free_mb=free * SESSION_COST_MB if read and free >= 0 else None,
            lean_line=self._lean_limit if read and self._lean_priced else None,
            lean_room=room,
            lean_priced=self._lean_priced and self._shares_now,
            held_by=held_by,
        )
        return snap

    def _fit_now(self, n: int) -> tuple[int | None, str | None]:
        """(How many of *n* parentless lean background claims :meth:`reserve` grants at
        once now, what holds the rest), by its rule, read only. Under a learned cap: no
        number, since each wake re-reads the cap, which a read-only forecast cannot follow.
        Else none while a throttle holds or anyone waits; else each at :meth:`_weight`
        up to the limit. Not foreseen: the terms session.md's agent budget names."""
        if self.learned_cap is not None and self._cap_on():
            return None, "learned_cap"
        if self.throttle_held():
            return 0, "throttle"
        if self._waiters:
            return 0, "width"
        limit, used, fit = self._limit or 0.0, self.in_use, 0
        limit = limit if self._low_line is None else min(limit, self._low_line)
        if self._lean_priced and self._shares_now:
            fit = max(0, math.floor((min(self._lean_limit, limit) - used) / LEAN_WEIGHT))
            used += fit * LEAN_WEIGHT
        fit += max(0, math.floor(limit - used))
        return (n, None) if fit >= n else (fit, "width")

    def forecast(self, n: int, now: float | None = None) -> dict[str, Any] | None:
        """Of *n* lean starts asked for now, about how many fit and how many will wait.

        From :meth:`report` alone: it reads nothing and grants nothing, so it is a
        forecast, not a grant, derived from that one report; under a learned cap ``room``,
        ``fit`` and ``wait`` are ``None``. ``None`` while the budget is off or holds no reading.
        """
        report = self.report(now)
        if not report["enabled"] or report["read_age_s"] is None or n < 1:
            return None
        room = report["lean_room"]
        fit = None if room is None else min(n, room)
        return {
            "asked": n,
            "room": room,
            "fit": fit,
            "wait": None if fit is None else n - fit,
            "read_age_s": report["read_age_s"],
            "lean_priced": report["lean_priced"],
            "held_by": None if fit == n else report["held_by"] or "width",
        }

    def limit(self) -> float:
        """The slot count, re-read at most every :data:`LIMIT_TTL_SECS`.

        On an event loop the gateway's budget answers from the last reading and has
        the next one taken on a thread (:meth:`_refresh`); with none yet it sets no
        limit, and a claim waits for the first (:meth:`fresh_reading`).
        """
        now = time.monotonic()
        if self._limit is None or now - self._limit_at > LIMIT_TTL_SECS:
            if self._read_off_loop and self._refresh() is not None:
                from kiro_crew import limits_off

                return limits_off.UNLIMITED if self._limit is None else self._limit
            self._apply(self._measure())
        assert self._limit is not None
        return self._limit

    def _refresh(self) -> "asyncio.Task[None] | None":
        """The one reading being taken on a thread, started when none is; ``None`` off a loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = self._refreshing
        if task is None or task.done() or task.get_loop() is not loop:
            task = self._refreshing = loop.create_task(self._read_and_apply(loop))
        return task

    async def _read_and_apply(self, loop: asyncio.AbstractEventLoop) -> None:
        from kiro_crew.executors import system_metrics_executor

        try:
            self._apply(await loop.run_in_executor(system_metrics_executor(), self._measure))
        except Exception:  # noqa: BLE001 - the last reading stands; the next ask takes another
            logger.warning("agent budget: a host reading failed", exc_info=True)
            return
        self._wake()

    def _reading_is_old(self) -> bool:
        return self._limit is None or time.monotonic() - self._limit_at > STALE_SECS

    async def fresh_reading(self) -> None:
        """Wait for a reading young enough to grant on, taken on a thread. While work
        comes in, each reading is asked for as the last one ages, so only the first claim,
        or the first after an idle time, waits; claims that wait together go on in the
        order they came. At most :data:`READING_WAIT_SECS`: past it the last reading
        serves, or with none the floor, until the one being taken lands."""
        if not self._reading_is_old():
            return
        task = self._refresh() if self._read_off_loop else None
        if task is not None:
            await asyncio.wait({task}, timeout=READING_WAIT_SECS)
            if self._limit is None:
                self._apply((0, 0, False))
                self._limit_at -= STALE_SECS + 1  # no reading: the next ask waits for one

    def _measure(self) -> tuple[int, int, bool]:
        """(The machine's slots, the free slots, whether the host is below main's danger
        line), read from the host: blocking, any thread, writes nothing here."""
        from kiro_crew import platform_compat

        machine = self._read_machine()
        # A Mac's reading is never taken (module doc).
        free = NOT_READ if platform_compat.IS_MACOS else self._read_free()
        return machine, free, free >= 0 and self.capacity.below_line()

    def _apply(self, reading: tuple[int, int, bool]) -> None:
        """Set the limit and the lines from *reading* and what is held now."""
        from kiro_crew import limits_off, platform_compat

        now = time.monotonic()
        machine, free, low = reading
        self._machine = machine
        if free >= 0:
            free = self._less_warm(free, now)
        self._free_read = free
        width: float
        if free < 0 and (self._memory_lifted() or platform_compat.IS_MACOS):
            # Nothing measured says memory is short: the machine's size, or no
            # width limit when that is unknown too.
            width = machine if machine > 0 else limits_off.UNLIMITED
            self._lean_priced = False
        else:
            self._lean_priced = free >= 0
            width = self.in_use + max(0, free)
            lean_line = width - PERSON_BURST_SLOTS
            if machine > 0:
                width = min(machine, width)
                lean_line = min(machine, lean_line)
            self._lean_limit = lean_line
        self._low_line = self.in_use if low else None
        self._limit = max(self._floor, width)
        self._limit_at = now

    def below_danger_line(self) -> bool:
        """:attr:`floor_lost` for the spawn gate, which lifts main's memory floor on it.
        An unknown host never lifts it: on a loop a missing or old reading answers True, so
        main's gate takes its own path, which stops there for a reading on a thread, and
        the re-entry has a new one here too (:meth:`fresh_reading`). Off a loop it is read
        here."""
        if self._reading_is_old():
            if self._read_off_loop and asyncio._get_running_loop() is not None:
                return True
            self._apply(self._measure())
        self.limit()
        return self.floor_lost

    def _limit_for(self, priority: int, since: float | None = None) -> float:
        """:meth:`limit` for a claim of *priority* in line since *since*: while the host is
        below main's danger line, agent work gets no floor and no room past the slots held
        at the reading, until it has waited :data:`LOW_HOLD_SECS`. A person's claim and a
        conductor's own keep the ordinary limit."""
        limit = self.limit()
        if self._low_line is None or priority <= PRIORITY_CONDUCTOR:
            return limit
        if since is not None and self._clock() - since >= LOW_HOLD_SECS:
            return limit
        return min(limit, self._low_line)

    # -- writes --

    def note_parent(self, key: str, parent: str) -> None:
        """Record that *key*'s work runs under *parent*'s (a sub-agent of a chat)."""
        if not self.enabled:
            return
        key, parent = canonical_key(key), canonical_key(parent)
        if key and parent and key != parent:
            if self._parents.get(key, "").startswith(workflow_run_key("")):
                return  # a run's step stays its run's child on whatever process it opens
            self._parents[key] = parent
            if len(self._parents) > _MAX_PARENTS:
                self._parents.pop(next(iter(self._parents)))

    def _fairest(self, index: int) -> int:
        """The waiter to admit instead of ``self._waiters[index]``: of the waiters of
        its class from there on, the one whose share holds the fewest slots. One that
        may not start now (its own account's throttle, its own limit) is passed over."""
        head = self._waiters[index]
        if head.share is None:
            return index
        held: dict[str, int] = {}
        for key, share in self._share_of.items():
            if key in self._held:
                held[share] = held.get(share, 0) + 1
        best, best_count = index, held.get(head.share, 0)
        throttled: dict[ThrottleKey, bool] = {}
        for at in range(index + 1, len(self._waiters)):
            waiter = self._waiters[at]
            if waiter.priority != head.priority:
                break
            if waiter.future.done() or waiter.share is None or waiter.key in self._held:
                continue
            count = held.get(waiter.share, 0)
            if count >= best_count:
                continue
            who = waiter.throttle
            if who not in throttled:
                throttled[who] = self._held_back(waiter.priority, waiter.key, who)
            limit = self._limit_for(waiter.priority, waiter.queued_at)
            if not throttled[who] and self._fits(self._weight(waiter.lean), limit):
                best, best_count = at, count
        return best

    async def acquire(
        self,
        key: str,
        *,
        priority: int = PRIORITY_BACKGROUND,
        share: str | None = None,
        lean: float = False,
        own_engine: "OwnEngine" = False,
        throttle: ThrottleKey = ANYONE,
        or_raise: Exception | None = None,
    ) -> None:
        """Hold *key*'s slot (or count another claim on it), waiting in line if full.

        *share* names the conductor whose work this is: within one class, the
        share holding the fewest slots is served first. *lean*: what a claim whose record
        read lean may weigh (``worker_mcp_selection.record_price``,
        :func:`~kiro_crew.agent_budget_price.lean_weight`), ``True`` for
        :data:`LEAN_WEIGHT` (module doc). *own_engine*: the placement keeps the claim's
        session on an engine of its own, so its slot weighs :data:`OWN_ENGINE_WEIGHT`;
        a callable is asked each time the claim is weighed, so a claim is priced when it
        is granted (:func:`_engine`). *throttle*: whose rate limit the turn will run
        under, as far as the caller knows (:meth:`bind_throttle` says the rest).
        *or_raise*: raised instead of waiting in the line, and the claim leaves nothing.
        """
        await self.reserve(
            key,
            1,
            priority=priority,
            share=share,
            lean=lean,
            own_engine=own_engine,
            throttle=throttle,
            or_raise=or_raise,
        )

    async def reserve(
        self,
        key: str,
        slots: int,
        *,
        priority: int = PRIORITY_BACKGROUND,
        share: str | None = None,
        lean: float = False,
        own_engine: "OwnEngine" = False,
        throttle: ThrottleKey = ANYONE,
        or_raise: Exception | None = None,
    ) -> None:
        """Hold up to *slots* slots for *key*: what is free when one is, at least one."""
        key = canonical_key(key)
        if not self.enabled or not key:
            return
        if key not in self._held:  # another claim on a held key asks for no room
            await self.fresh_reading()
        # Lean prices one slot: a person's claim and a reserve of more weigh whole slots.
        lean = LEAN_WEIGHT if lean is True else float(lean)
        lean = lean if priority != PRIORITY_PERSON and slots == 1 else 0.0
        own_engine = own_engine if slots == 1 else False
        if priority == PRIORITY_PERSON:  # also on a key background work holds
            self._person_keys.add(key)
        counted = key in self._held and self._held[key].counts
        if self._claim_again(key, priority):
            if counted and not self._held[key].counts:
                self._wake()  # one agent turn fewer under the learned cap
            return
        if priority == PRIORITY_PERSON_CHILD:
            self._person_children.add(key)
        if share:
            self._share_of[key] = share
        parent = self._parent_of(key)
        if parent is not None and parent in self._held:
            throttle = throttle.filled(self._held[parent].throttle)
        if parent is not None and self._lend(key, parent, own_engine, throttle):
            return
        limit = self.limit()
        if lean:
            self._read_shares()
        weight = self._weight(lean, own_engine)
        slots = max(1, min(slots, int(limit)))
        if parent is not None:
            priority = min(priority, PRIORITY_CHILD)
        if priority == PRIORITY_RUNNING_CHILD and parent is not None and parent not in self._held:
            priority = PRIORITY_CHILD
        limit = self._limit_for(priority)
        if not self._waiters:
            self._lift_caps()
        fits = not self._waiters and self._fits(self._asks(priority, weight), limit)
        held_back = self._held_back(priority, key, throttle)
        if fits and not held_back:
            room = max(1, int((limit - self.in_use) / weight))
            held = _Held(min(slots, room), weight=weight, agent=_is_agent(priority))
            held.throttle = throttle
            self._grant(key, _priced(held, own_engine))
            return
        if not held_back and cron_wake_fabric.take_seat(self, key, priority, throttle, own_engine):
            return
        if priority == PRIORITY_PERSON and self._may_overdraw():
            over = _Held(1, weight=weight, overdraft=True, throttle=throttle)
            self._grant(key, _priced(over, own_engine))
            return
        if or_raise is not None:
            self._drop_marks(key)
            raise or_raise
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        waiter = _Waiter(
            priority, next(self._seq), key, slots, parent, future, self._clock(), share, lean
        )
        waiter.own_engine, waiter.throttle = own_engine, throttle
        self._waiters.append(waiter)
        self._waiters.sort()
        # The limit read above may have grown: admit whoever now fits, in line order.
        self._wake()
        if not future.done():
            # The parenthesis keeps its whole-number shape for every reader that
            # greps it; the weight sum, the lean holders and what holds the line follow it.
            logger.info(
                "agent budget: queued (in use %d of %d, %d waiting) weight %.2f, lean %d, held by %s",
                math.ceil(self.in_use),
                int(limit),
                self.waiting,
                self.in_use,
                self._lean_held,
                self._holder(),
            )
            self._arm_recheck(loop)
        try:
            if not future.done():
                with self.waits.note(key, lambda: budget_wait(self, waiter), parent):
                    await future
        except BaseException:
            if future.done() and not future.cancelled():
                self.end_claim(key)  # granted just as it was cancelled: give it back
                raise
            if waiter in self._waiters:  # else a pass of the line dropped it first
                self._waiters.remove(waiter)
                if self._waiters and self._recheck_handle is not None:
                    # It may have held others back: one pass for all cancelled together.
                    self._recheck_handle.cancel()
                    self._recheck_handle = loop.call_later(0, self._recheck, loop)
            self._drop_marks(key)
            raise

    def _drop_marks(self, key: str) -> None:
        """Forget *key*'s class and share, unless a claim of it holds a slot or waits."""
        if key not in self._held and all(w.key != key for w in self._waiters):
            self._person_keys.discard(key)
            self._person_children.discard(key)
            self._share_of.pop(key, None)

    def take_now(self, key: str, own_engine: "OwnEngine" = False) -> None:
        """Count a claim on *key* without waiting, over a full budget if need be, at the
        price *own_engine* gives it (:meth:`acquire`)."""
        key = canonical_key(key)
        if not self.enabled or not key or self._claim_again(key):
            return
        self._grant(key, _priced(_Held(1, weight=self._weight(0.0, own_engine)), own_engine))

    def release(self, key: str) -> None:
        """End one claim on *key*; its slot goes back once its last claim ends."""
        key = canonical_key(key)
        if key in self._given_back:
            # This holder's claim was already given back (:meth:`give_back`).
            self._given_back.discard(key)
            return
        self.end_claim(key)

    def end_claim(self, key: str) -> None:
        """End one claim on *key* that nobody gave back: a failed claim ends its own, and
        leaves another holder's :meth:`give_back` for that holder's release."""
        key = canonical_key(key)
        held = self._held.get(key)
        if held is None:
            return
        held.claims -= 1
        if held.claims <= 0:
            self._forget(key)

    async def weigh_whole(
        self, key: str, paused: Callable[[bool], object], bound: float, own_engine: bool = False
    ) -> None:
        """Weigh *key*'s claim as one whole slot of its own: its session now takes a process of
        its own. A lean slot is raised to whole; a borrower stops borrowing, and the slot it
        borrowed is its lender's again. *own_engine*: that process is a KAS engine of its
        own, so the slot weighs :data:`OWN_ENGINE_WEIGHT`, a whole slot raised to it too.

        The claim keeps its slot, claims and parent. Room for the rest is waited for in line
        in the child's own class, under a key that borrows from nobody, for at most *bound*
        seconds (``paused(True)`` / ``paused(False)`` around the wait), then taken over the
        limit if need be, as :meth:`take_now` takes one: a run already admitted is never
        ended for room. The placeholder goes without a release, so the learned cap counts no
        turn as ended. A slot of its own at that weight or more, or an unheld key, is left.
        """
        key = canonical_key(key)
        held = self._held.get(key)
        whole = OWN_ENGINE_WEIGHT if own_engine else 1.0
        if held is None or (held.weight >= whole if held.slots else held.lender is None):
            return
        room = f"{key}{_WHOLE_ROOM}"
        running = self._parent_of(key) in self._held
        rank = PRIORITY_RUNNING_CHILD if running else PRIORITY_CHILD
        # What the claim does not hold yet: a borrower's slot is its lender's.
        rest = _MainPrice(whole - held.weight if held.slots else whole)
        paused(True)
        try:
            claim = self.reserve(room, 1, priority=rank, own_engine=rest, throttle=held.throttle)
            await asyncio.wait_for(claim, bound)
        except asyncio.TimeoutError:
            pass  # bounded: the whole slot is then taken over the limit
        finally:
            paused(False)
        if (placeholder := self._pop_held(room, into=key)) is not None:
            self._in_use -= placeholder.slots * placeholder.weight
            self._lean_held -= int(placeholder.weight < 1.0)
            self._count(placeholder, -1)
        if self._held.get(key) is held and held.slots and held.weight < whole:
            self._in_use += held.slots * (whole - held.weight)
            self._lean_held -= int(held.weight < 1.0)
            held.weight = whole
        elif self._held.get(key) is held and held.lender is not None:
            self._unlend(key, held.lender)
            self._in_use += whole
            held.slots, held.lender, held.weight = 1, None, whole
            self._wake()  # the lender may lend again

    def give_back(self, key: str) -> None:
        """End one claim on *key* now, and let the holder's one later release do nothing.

        For a holder that keeps its lease across an idle listening life: that life
        is not active work. Only its own claim goes; another turn's claim on the
        key keeps its count. The holder re-claims after a clear or a reset and
        gives that claim back too, but releases once at the end of its life, so a
        key owes at most one release, however often it gives back.
        """
        key = canonical_key(key)
        held = self._held.get(key)
        if held is None:
            return
        held.claims -= 1
        if held.claims <= 0:
            self._forget(key)
        self._given_back.add(key)

    # -- internals --

    def _read_shares(self) -> None:
        """Read whether a lean claim's engine shares chats, once per pass of the line."""
        reader = self._engine_shares
        if reader is None:
            from kiro_crew.worker_mcp_selection import engine_shares_now

            reader = engine_shares_now
        try:
            self._shares_now = bool(reader())
        except Exception:  # noqa: BLE001 - an unreadable answer prices whole slots
            self._shares_now = False

    def _weight(self, lean: float, own_engine: "OwnEngine" = False) -> float:
        """What a claim's slot weighs now: :data:`OWN_ENGINE_WEIGHT` for an own-engine
        claim, *lean* for a lean claim while a free reading stands behind
        the limit and it fits under the lean line (:data:`PERSON_BURST_SLOTS` short of
        it), else the price's ``floor`` (:data:`EVERY_SERVER_WEIGHT` for a claim that
        keeps every server), else one slot."""
        if _engine(own_engine):
            return OWN_ENGINE_WEIGHT
        if (
            lean
            and self._lean_priced
            and self._shares_now
            and self.in_use + lean <= self._lean_limit
        ):
            return lean
        return max(lean, float(getattr(own_engine, "floor", 1.0)))

    def _fits(self, weight: float, limit: float) -> bool:
        """Whether one more slot of *weight* fits *limit*, or :meth:`_line` for a heavy one.
        A heavy one *limit* can never hold runs alone, once nothing else is held; a claim
        main's danger line holds back (:meth:`_limit_for`) does not."""
        if weight > max(1.0, limit) and (self._low_line is None or limit > self._low_line):
            return self.in_use < LEAN_WEIGHT / 2  # a sum of weights, so not exactly 0
        return self.in_use + weight <= self._line(weight, limit)

    def _line(self, weight: float, limit: float) -> float:
        """A heavy claim fits the lean line, floored at half *limit*, MIN_SLOTS and its weight."""
        if weight <= 1.0 or not self._lean_priced:
            return limit
        return min(limit, max(self._lean_limit, limit // 2, MIN_SLOTS, weight))

    def _claim_again(self, key: str, priority: int = PRIORITY_BACKGROUND) -> bool:
        # Another claim on a held key: its slot keeps the weight it was granted. A
        # person's or a conductor's makes the turn theirs, which no throttle counts.
        held = self._held.get(key)
        if held is None:
            return False
        held.claims += 1
        if held.agent and not _is_agent(priority):
            self._count(held, -1)
            held.agent = False
        return True

    @staticmethod
    def _asks(priority: int, weight: float) -> float:
        """The room a claim of *weight* must find: a person's asks for one slot and is
        charged *weight*, so the price of an engine never makes a person wait."""
        return 1.0 if priority == PRIORITY_PERSON else weight

    def _may_overdraw(self) -> bool:
        """Whether a person's turn may run past the limit now: the budget is full
        (a person's slot does not fit), no earlier person waits, and fewer than
        :data:`PERSON_OVERDRAFT` do."""
        if self._fits(1.0, self.limit()):
            return False
        if any(w.priority == PRIORITY_PERSON and not w.future.done() for w in self._waiters):
            return False
        return self.overdrawn < PERSON_OVERDRAFT

    def _promote_aged(self) -> None:
        """Serve background work that waited :data:`BACKGROUND_PROMOTE_SECS` as a child's."""
        now = self._clock()
        moved = False
        for waiter in self._waiters:
            if (
                waiter.priority == PRIORITY_BACKGROUND
                and now - waiter.queued_at >= BACKGROUND_PROMOTE_SECS
            ):
                waiter.priority = PRIORITY_CHILD
                moved = True
        if moved:
            self._waiters.sort()

    def _parent_of(self, key: str) -> str | None:
        parent = self._parents.get(key)
        return parent if parent != key else None

    def _can_lend(self, parent: str | None) -> bool:
        """Whether *parent* has a slot to lend: each it holds, and a borrower its one.

        A borrower lends on the slot it borrowed, so a chain (a sub-agent's own
        sub-agent, a step of a run that borrowed its launcher's slot) always has
        one link running and a full budget of parents waiting cannot deadlock. A lean slot
        lends nothing: it is priced for its own session only, so a child takes its own claim.
        """
        held = self._held.get(parent) if parent is not None else None
        if held is None or held.weight < 1.0:
            return False
        return len(self._lent.get(parent or "", ())) < max(held.slots, 1)

    def _lend(
        self,
        key: str,
        parent: str,
        price: "OwnEngine" = False,
        throttle: ThrottleKey = ANYONE,
    ) -> bool:
        """Lend *parent*'s slot to *key*. A claim main prices (``main_price``) is charged its
        whole price here, the lent seat being part of it: one slot weighing the rest, which
        nothing tops up later. Its line may stand over the limit by that rest, so a chain of
        parents stays live."""
        if not self._can_lend(parent):
            return False
        self._lent.setdefault(parent, set()).add(key)
        rest = price.floor - 1.0 if isinstance(price, _MainPrice) else 0.0
        slots, weight = (1, rest) if rest >= 1.0 else (0, 1.0)
        loan = _Held(slots, weight=weight, lender=parent, agent=True, throttle=throttle)
        self._grant(key, loan)
        return True

    def _grant(self, key: str, held: _Held) -> None:
        self._throttle_granted(key, held)
        if not held.overdraft:
            self._in_use += held.slots * held.weight
        if held.weight < 1.0:
            self._lean_held += 1
        self._held[key] = held
        if held.slots:
            self._warm[key] = (time.monotonic(), held.slots * held.weight * SESSION_COST_MB)
        gateway_rest_fabric.wake_probe()

    def _pop_held(self, key: str, into: str | None = None) -> Any:
        """Take *key*'s grant (``None`` when unheld) out of :attr:`_held` with its warm charge:
        the one way a grant leaves. *into*: the claim that took over its slot keeps the charge."""
        warm = self._warm.pop(key, None)
        if warm is not None and into is not None and into in self._held:
            at, mb = self._warm.get(into, (warm[0], 0.0))
            self._warm[into] = (max(at, warm[0]), mb + warm[1])
        return self._held.pop(key, None)

    def _unlend(self, key: str, lender: str) -> None:
        """Drop *key* from the children borrowing *lender*'s slot."""
        borrowers = self._lent.get(lender)
        if borrowers is not None:
            borrowers.discard(key)
            if not borrowers:
                del self._lent[lender]

    def _forget(self, key: str) -> None:
        held = self._pop_held(key)
        if not held.overdraft:
            self._in_use -= held.slots * held.weight
        if held.weight < 1.0:
            self._lean_held -= 1
        self._throttle_ended(key, held)
        self._person_keys.discard(key)
        self._person_children.discard(key)
        self._share_of.pop(key, None)
        if held.lender is not None:
            self._unlend(key, held.lender)
        # A borrower outliving its lender takes the slot it borrowed as its own, even
        # over the limit: left unpaid, a parent that ends a turn per sub-agent it
        # spawns would run any number of them on no slot at all.
        for child in self._lent.pop(key, ()):
            orphan = self._held.get(child)
            if orphan is not None and orphan.lender == key:
                self._in_use += 1  # the lent seat is its own now
                orphan.weight += orphan.slots  # a priced loan's slot: its whole price
                orphan.slots, orphan.lender = 1, None
        self._parents.pop(key, None)
        self._wake()

    def _arm_recheck(self, loop: asyncio.AbstractEventLoop) -> None:
        """Re-read the limit after its cache age while anyone waits.

        A full budget whose holders all wait on their own queued work releases
        nothing, so without this a limit that grew (memory freed) would never be
        seen and the line would never move. It also runs while an admitted turn
        waits on the learned cap after its retry sleep: the cap's lift is due on
        time alone, and nothing else may ask for a place to check it.
        """
        if self._recheck_handle is None and (self._waiters or self._all_resumers()):
            delay = max(LIMIT_TTL_SECS, _RECHECK_MIN_SECS)
            self._recheck_handle = loop.call_later(delay, self._recheck, loop)

    def _recheck(self, loop: asyncio.AbstractEventLoop) -> None:
        self._recheck_handle = None
        self._age_caps()
        self._wake()
        if self._waiters and self._clock() >= self._next_wait_log:
            self._next_wait_log = self._clock() + WAIT_LOG_SECS
            logger.info("agent budget: %d waiting, held by %s", self.waiting, self._holder())
        self._arm_recheck(loop)

    def _reprice(self) -> None:
        """Weigh a held claim at its price's ``floor`` (one slot, or
        :data:`EVERY_SERVER_WEIGHT`) once the price that gave it an engine's weight says
        the engine shares; a release then gives back what it then holds."""
        for held in self._held.values():
            if callable(held.price) and not _engine(held.price):
                floor, held.price = float(getattr(held.price, "floor", 1.0)), False
                if not held.overdraft:
                    self._in_use -= held.slots * (held.weight - floor)
                held.weight = floor

    def _wake(self) -> None:
        self._reprice()
        self._wake_resumers()
        if not self._waiters:
            self._disarm_recheck_if_idle()
            return
        self._promote_aged()
        self.limit()  # the reading each waiter's own limit is taken of
        self._read_shares()
        index, ahead = 0, 0.0
        while index < len(self._waiters):
            waiter = self._waiters[index]
            if waiter.future.done():
                self._waiters.pop(index)
                continue
            if waiter.key in self._held:
                self._waiters.pop(index)
                self._claim_again(waiter.key, waiter.priority)
                waiter.future.set_result(None)
                continue
            parent = waiter.parent
            if parent is not None and self._lend(
                waiter.key, parent, waiter.own_engine, waiter.throttle
            ):
                self._waiters.pop(index)
                waiter.future.set_result(None)
                continue
            if self._held_back(waiter.priority, waiter.key, waiter.throttle):
                # A fresh throttle: agent work waits, a person behind it may pass.
                index += 1
                continue
            if cron_wake_fabric.take_waiters_seat(self, waiter):
                self._waiters.pop(index)
                waiter.future.set_result(None)
                continue
            limit = self._limit_for(waiter.priority, waiter.queued_at)
            # The price is asked only when the claim could fit at a slot: an engine
            # weighs more, so a full budget asks no waiter's price.
            weight = self._weight(waiter.lean)
            if self._fits(weight, limit):
                weight = self._weight(waiter.lean, waiter.own_engine)
            asks = self._asks(waiter.priority, weight)
            if not self._fits(asks, limit) or (ahead and asks > 1.0):
                if (
                    waiter.priority == PRIORITY_PERSON
                    and index == 0
                    and self.overdrawn < PERSON_OVERDRAFT
                ):
                    self._waiters.pop(0)
                    weight = self._weight(0.0, waiter.own_engine)
                    over = _Held(1, weight=weight, overdraft=True, throttle=waiter.throttle)
                    self._grant(waiter.key, _priced(over, waiter.own_engine))
                    waiter.future.set_result(None)
                    continue
                # Full: only a later child its parent can carry may pass the head,
                # so the line keeps its order for everyone else.
                if self._machine <= 0 or weight <= max(self._floor, self._machine):
                    ahead = max(ahead, weight)
                index += 1
                continue
            if ahead and self.in_use + ahead > limit:
                index += 1  # held behind the head; a later lent child still passes
                continue
            chosen = self._fairest(index)
            if chosen != index:
                # The fairest share's claim weighs more than the room left; the one
                # that fits is served, so a lean head is never held by a heavier pick.
                pick = self._waiters[chosen]
                other = self._weight(pick.lean, pick.own_engine)
                own_limit = self._limit_for(pick.priority, pick.queued_at)
                if self._fits(other, own_limit) and not (ahead and other > 1.0):
                    weight, limit = other, own_limit
                else:
                    chosen = index
            waiter = self._waiters.pop(chosen)
            room = max(1, int((limit - self.in_use) / weight))
            held = _Held(min(waiter.slots, room), weight=weight, agent=_is_agent(waiter.priority))
            held.throttle = waiter.throttle
            self._grant(waiter.key, _priced(held, waiter.own_engine))
            waiter.future.set_result(None)

    def _disarm_recheck_if_idle(self) -> None:
        if self._recheck_handle is not None and not self._waiters and not self._all_resumers():
            self._recheck_handle.cancel()
            self._recheck_handle = None

    def _reset_for_tests(self) -> None:
        if self._recheck_handle is not None:
            self._recheck_handle.cancel()
            self._recheck_handle = None
        self._reset_throttles()
        self._person_keys.clear()
        self._person_children.clear()
        self._share_of.clear()
        for waiter in self._waiters:
            if not waiter.future.done():
                waiter.future.cancel()
        self._limit = None
        self._refreshing = None
        self._low_line = None
        self._limit_at = 0.0
        self._free_read = NOT_READ
        self._held.clear()
        self._in_use = 0
        self._lean_held = 0
        self._lean_priced = False
        self._lean_limit = 0.0
        self._parents.clear()
        self._lent.clear()
        self._given_back.clear()
        self._waiters.clear()
        self._warm.clear()
        self._warm_founds.clear()
        self.waits.clear()


#: The gateway's one budget.
AGENT_BUDGET = AgentBudget(capacity=EngineCapacity(), read_off_loop=True)


@contextlib.asynccontextmanager
async def hold(
    key: str,
    *,
    parent: str = "",
    priority: int = PRIORITY_CHILD,
    lean: "bool | float | Callable[[], Awaitable[bool]]" = False,
    own_engine: "OwnEngine" = False,
    bound: float = 0,
    throttle: "ThrottleKey | Callable[[], Awaitable[ThrottleKey]]" = ANYONE,
) -> AsyncIterator[None]:
    """Hold *key*'s slot for the block, as *parent*'s child when one is named; *lean*
    and *throttle* may be async callables, awaited only while the budget runs. Disabled: yields at
    once and calls nothing. Fabric-only: main's path reads the switch first. *bound*: main's
    wait for memory (0 none), past which the start fails to its parent with main's text; time
    spent waiting for a slot, or for its account's throttle, is no part of it
    (:func:`~kiro_crew.start_waits_fabric.bounded`)."""
    if not AGENT_BUDGET.enabled:
        yield
        return
    if parent:
        AGENT_BUDGET.note_parent(key, parent)
    lean = await lean() if callable(lean) else lean
    who = throttle if isinstance(throttle, ThrottleKey) else await throttle()
    async with bounded(AGENT_BUDGET.waits, canonical_key(key), bound):
        await AGENT_BUDGET.acquire(
            key, priority=priority, lean=lean, own_engine=own_engine, throttle=who
        )
    try:
        yield
    finally:
        AGENT_BUDGET.release(key)


def workflow_run_key(run_id: str) -> str:
    """The key a Crew workflow run holds its reserved width under."""
    return f"wf-run:{run_id}"


class _AdmittingLatch(threading.local):
    """The latch of the sub-agent spawn this thread is admitting now (:func:`admitting`),
    which ``SubagentInfo.person_child``'s default reads. Per thread and set only for the
    synchronous call, so a task, a callback or a thread that call starts, which runs after
    it returns or elsewhere, reads False: unlike a context variable, nothing copies it."""

    value = False


ADMITTING = _AdmittingLatch()


def admitting(latch: bool, admit: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """``admit(*args, **kwargs)`` with *latch* as the ``person_child`` of every record
    it builds: the one writer of the field, whichever entry path starts the run. A nested
    admission (a drain inside the gate) sets its own and gives the outer one back."""
    outer, ADMITTING.value = ADMITTING.value, latch
    try:
        return admit(*args, **kwargs)
    finally:
        ADMITTING.value = outer


def person_child(parent_key: str, sessions: Any) -> bool:
    """Whether a sub-agent spawned now under *parent_key* is a person's own, read once
    at spawn and kept on its record: the parent is no sub-agent, the budget is on, and
    the turn holding the parent's permit, the one asking for the sub-agent, claimed it
    as a person's turn (``claims_fabric.person_turn_holds``). A cron, reminder,
    monitor or report wake of the same chat, a conductor's or a Bot's own turn, reads
    its own class even while a person's claim on the key is still held."""
    if not parent_key:  # None or empty: no chat asked, so plain, and nothing raises
        return False
    on = AGENT_BUDGET.enabled and not parent_key.startswith("subagent:")
    if not on:
        return False
    from kiro_crew.claims_fabric import person_turn_holds

    return person_turn_holds(sessions, parent_key)


def priority_of(start_priority: Any) -> int:
    """The line class of a start: a person's first, background work last."""
    from kiro_crew.start_priority import StartPriority

    return PRIORITY_PERSON if start_priority is StartPriority.FOREGROUND else PRIORITY_BACKGROUND


# This module is the facade of the agent budget's family: ``agent_budget_records`` owns
# its two records (``_Held``, ``_Waiter``), ``agent_budget_price`` owns what one session or
# claim costs, ``fabric_engine_capacity`` owns the background floor, the line's classes and
# the throttles, and every name is reached here. A write through this module
# (``monkeypatch.setattr``, ``mock.patch``) reaches every member holding the name
# (:mod:`kiro_crew._facade_mirror`); the owners never import this module at run time.
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.agent_budget_records",
    "kiro_crew.agent_budget_price",
    "kiro_crew.fabric_engine_capacity",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
