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
frees. The free memory already excludes what the running sessions use, so the
slots they hold are added back, not counted twice. Measured on the Runtime Fabric
box (KAS 0.66.117, gateway on): 64 workflow steps at once on shared engines held
about 127 MB each, so :data:`SESSION_COST_MB` is 128. The limit never falls below
:data:`MIN_SLOTS` and never rises past the slots the whole machine buys
(:func:`machine_slots`: physical memory, or the container's cgroup limit when that
is lower, less :data:`RESERVE_MB`, over the same cost). That ceiling is what keeps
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
own turns, then a person's own sub-agents (:func:`person_child`), then other
children, then background work (a dispatched worker's turns among
it), first come first served within each, except that among workers the
conductor whose workers hold the fewest slots goes first (``turn_class``). A person is never kept
waiting by a full budget: up to :data:`PERSON_OVERDRAFT` of a person's turns run
past the limit, borrowing a slot nobody gives up, so nothing running is
interrupted. Background work that has waited :data:`BACKGROUND_PROMOTE_SECS` moves
up to the children's class, so a steady stream of children cannot starve it; it
stays behind a person's own sub-agents. Those are agent work like any child: the
learned cap and a throttle hold them, they never overdraw, and the first borrows
its parent's slot as any child does.

Throttles. A per-account rate throttle teaches a cap on the agent turns (children
and background work) that run at once (:mod:`kiro_crew.learned_throttle_cap`); past
it agent work waits in this line, holding no session. Until the first such throttle
there is no cap. The cap counts only agent turns that may have a model call in
flight: a turn asleep before its own retry (:meth:`AgentBudget.off_cap`) and a turn
whose every open tool call has been parkable for :data:`PARK_SECS`
(:meth:`AgentBudget.note_in_tool`, reported by its session handle) keep their slot
and stop counting, one state per held turn moved by one function. Any other
throttle holds new agent turns for
:data:`THROTTLE_HOLD_SECS`, or for the server's retry-after when it sent one. A
person's turns and a conductor's own are never held by either.
The budget runs only with the runtime fabric on (``limits_off.AGENT_BUDGET`` is
fabric-only); it has no switch of its own.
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
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable

from kiro_crew import _facade_mirror
from kiro_crew.agent_budget_price import (
    LEAN_WEIGHT,
    OWN_ENGINE_WEIGHT,
    SESSION_COST_MB,
    _engine,
    _MainPrice,
    _priced,
)
from kiro_crew.messaging.link import canonical_key

if TYPE_CHECKING:
    from kiro_crew.agent_budget_price import (  # noqa: F401
        EVERY_SERVER_WEIGHT,
        LEAN_SESSION_COST_MB,
        OWN_ENGINE_COST_MB,
        OwnEngine,
        main_price,
        shared_session_price_gb,
    )
    from kiro_crew.learned_throttle_cap import LearnedCap, StartWidth

logger = logging.getLogger(__name__)

#: The largest person burst measured, in whole slots: a 32 GB host run, the
#: probe set at the 200 step (three new chats with every server, an MCP call, a
#: browser read) raised the working set 4312 MB within about 30 s; 34 slots are
#: 4352 MB. Lean claims leave this much of the free reading to non-lean turns.
PERSON_BURST_SLOTS = 34
#: Memory kept free for the gateway, the engines' own baseline and the host.
RESERVE_MB = 2048
MIN_SLOTS = 4
LIMIT_TTL_SECS = 30.0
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
#: The suffix of :meth:`AgentBudget.weigh_whole`'s placeholder key.
_WHOLE_ROOM = "#whole"

#: Wait-line classes, lowest first.
PRIORITY_PERSON = 0
#: A conductor's own turns: its wakes from worker reports, its patrol cycles
#: (``turn_class``). After a person's, before its workers', so a fleet's turns never
#: queue ahead of the conductor that has to read them.
PRIORITY_CONDUCTOR = 1
#: A sub-agent a person's own turn spawned, depth 1 (:func:`person_child`): ahead of
#: every other child and of aged background work, behind a conductor's own turns.
PRIORITY_PERSON_CHILD = 2
PRIORITY_CHILD = 3
PRIORITY_BACKGROUND = 4
#: A person's turns that may run past a full budget at once. Each costs one more
#: active session (:data:`SESSION_COST_MB`), well inside :data:`RESERVE_MB`.
PERSON_OVERDRAFT = 8
#: How long background work waits before it is served as a child's.
BACKGROUND_PROMOTE_SECS = 120.0
#: How long no new agent turn starts after a throttle that does not teach the learned
#: cap and names no retry-after (:meth:`AgentBudget.note_throttle`). A person's turn
#: still starts. On a test host, 32 sub-agents kept the account
#: throttled and a person's first reply took 20-63 s; turns already running keep running.
THROTTLE_HOLD_SECS = 30.0
#: The longest hold a server's retry-after buys: the longest one transient retry
#: waits (``backend_errors.TRANSIENT_DELAY_CAP``).
RETRY_AFTER_HOLD_MAX_SECS = 60.0
#: How long every open tool call of an agent turn stays parkable before the turn
#: stops counting against the learned cap (:meth:`AgentBudget.note_in_tool`): the
#: cap's own clean window (``adaptive.policy.DEFAULT_INCREASE_CLEAN_SECS``, pinned
#: equal by a test), so a turn between two quick calls still counts. A literal: the
#: gateway's boot imports this module and must not load ``kiro_crew.adaptive``.
PARK_SECS = 30.0
#: The longest a person's throttled turn waits before it is sent again: one engine
#: attempt (``THROTTLE_RETRY_BASE_DELAY``), never the cooldown agent turns share.
PERSON_THROTTLE_DELAY_SECS = 6.0
#: The longest a parked turn coming back is held (:meth:`AgentBudget.takes_return`):
#: the longest wait of a worker's own automatic resume (``worker_recovery.MAX_DELAY_SECS``).
RETURN_HOLD_MAX_SECS = 600.0
#: The longest a person's throttle pauses those releases: four tries of the
#: person's ladder, each one engine attempt and the :data:`PERSON_THROTTLE_DELAY_SECS`
#: wait (about 6 s each).
PERSON_PAUSE_SECS = 4 * 2 * PERSON_THROTTLE_DELAY_SECS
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
    """:func:`machine_slots` of physical memory, or of the container's limit when lower."""
    from kiro_crew import platform_compat
    from kiro_crew.subagent import _container_cgroup_reading

    try:
        total_mb = int(platform_compat.host_total_mib())
        limit_bytes = _container_cgroup_reading()[0] if platform_compat.IS_LINUX else None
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


@dataclass(order=True)
class _Waiter:
    priority: int
    seq: int
    key: str = field(compare=False)
    slots: int = field(compare=False)
    parent: str | None = field(compare=False)
    future: "asyncio.Future[None]" = field(compare=False)
    queued_at: float = field(default=0.0, compare=False)
    #: The conductor whose work this is (``turn_class``): within a class, the share
    #: holding the fewest slots goes first.
    share: str | None = field(default=None, compare=False)
    #: Whether the claim read lean (``acquire``'s *lean*); its weight is decided
    #: when it is granted.
    lean: bool = field(default=False, compare=False)
    #: Whether the claim's session runs on an engine of its own (``acquire``'s *own_engine*).
    own_engine: "OwnEngine" = field(default=False, compare=False)


@dataclass
class _Held:
    slots: int
    claims: int = 1
    #: What each of its slots weighs: 1, :data:`LEAN_WEIGHT`, :data:`EVERY_SERVER_WEIGHT`
    #: or :data:`OWN_ENGINE_WEIGHT`.
    weight: float = 1.0
    #: The parent whose slot this key borrows, if any: ``slots == 0``, or one slot
    #: weighing the rest of a price main sets past that seat (:meth:`AgentBudget._lend`).
    lender: str | None = None
    #: A person's turn admitted past a full budget (:data:`PERSON_OVERDRAFT`).
    overdraft: bool = False
    #: An agent turn (a child's or background work's): what the learned cap may count.
    agent: bool = False
    #: Asleep before its own retry (:meth:`AgentBudget.off_cap`).
    retrying: bool = False
    #: In a tool call past :data:`PARK_SECS` (:meth:`AgentBudget.note_in_tool`).
    parked: bool = False
    #: Its last report took it out of a park: a hold may take it (:meth:`AgentBudget.takes_return`).
    returned: bool = False
    held_kind: bool = False  # takes_return took its return: a kind the return gate holds
    #: The price asked at grant that gave it an engine's weight, asked again until it
    #: says shared (:meth:`AgentBudget._reprice`).
    price: "OwnEngine" = False

    @property
    def counts(self) -> bool:
        """Whether the learned cap counts this turn now: an agent turn with a model
        call possibly in flight."""
        return self.agent and not self.retrying and not self.parked


class AgentBudget:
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
    ) -> None:
        self._read_free = read_free
        self._read_machine = read_machine
        #: Whether a lean claim's engine shares chats now
        #: (``worker_mcp_selection.engine_shares_now`` when not given).
        self._engine_shares = engine_shares
        #: Its answer for the pass of the line being weighed (:meth:`_read_shares`).
        self._shares_now = False
        self._memory_lifted = memory_lifted
        #: Whether a per-account throttle teaches the learned cap
        #: (``learned_throttle_cap.enabled_now`` when not given).
        self._cap_enabled = cap_enabled
        self._learned: LearnedCap | None = None
        #: Held keys the learned cap counts (``_Held.counts``), kept as a count and
        #: moved only by :meth:`_recount`, :meth:`_grant` and :meth:`_forget`.
        self._agents = 0
        self._held_kind_agents = 0  # held_kind ones of _agents, moved with it; the width bounds it
        #: Held agent turns parked in a tool call, kept as a count.
        self._parked = 0
        #: key -> when its open tool calls all turned parkable (``clock``), in that
        #: order; a key leaves when it parks or its calls stop being parkable.
        self._in_tool: dict[str, float] = {}
        #: Parkable reports naming a key that holds no slot (:meth:`note_in_tool`).
        self._park_unknown = 0
        #: The held slots' weights, overdraft aside (:attr:`in_use`), kept as a sum: the line
        #: reads it for every waiter it walks, and a sum over thousands of holders
        #: per waiter blocked the loop for minutes at 2000 held and 2000 waiting.
        self._in_use: float = 0
        #: Agent turns back from a retry sleep or a park, waiting for room: (key, future).
        self._resumers: list[tuple[str, asyncio.Future[None]]] = []
        #: The ones :meth:`takes_return` holds: only these wait out a person's pause.
        self._returns: weakref.WeakSet[asyncio.Future[None]] = weakref.WeakSet()
        self._start_width: StartWidth | None = None
        #: A person's throttle pauses releases until then, or until that person's
        #: retry ran (a grant, then its release).
        self._pause_until = 0.0
        self._paused_for = ""
        self._pause_granted = False
        #: When the line last let a return hold or an off_cap waiter go (``clock``).
        self._line_moved_at = 0.0
        #: The switch's last reading and when (``clock``), re-read at most each second.
        self._cap_on_at = float("-inf")
        self._cap_on_value = False
        self._clock = clock
        self._floor = floor
        self._limit: float | None = None
        self._limit_at = 0.0
        #: The free slots the last reading found (:data:`NOT_READ` when it took none),
        #: kept only for :meth:`report`.
        self._free_read = NOT_READ
        #: Whether the last reading was a free reading: only then may a claim weigh
        #: less than one slot (module doc).
        self._lean_priced = False
        #: The machine's slots at the reading (0: unknown), the most a claim can ever get.
        self._machine = 0
        #: The line under which a lean claim takes the lean price, set at the reading.
        self._lean_limit = 0.0
        #: Held keys weighing :data:`LEAN_WEIGHT`, kept as a count.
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
        #: Keys holding or waiting for a slot as a person's turn.
        self._person_keys: set[str] = set()
        #: Keys holding or waiting for a slot as a person's own sub-agent
        #: (``PRIORITY_PERSON_CHILD``, the class its spawn latched): their held returns
        #: go first among held returns (:meth:`takes_return`).
        self._person_children: set[str] = set()
        #: key -> the share (owning conductor) a held slot counts against.
        self._share_of: dict[str, str] = {}
        #: Until when (``clock``) a fresh throttle holds new agent turns back.
        self._throttle_until = 0.0
        self._hold_handle: asyncio.TimerHandle | None = None
        self._next_wait_log = float("-inf")
        #: key -> (when, MB) of each slot granted in the last :data:`WARM_SECS`, and the
        #: same for each engine founding (:meth:`note_founding`), on ``time.monotonic``.
        self._warm: dict[str, tuple[float, float]] = {}
        self._warm_founds: list[tuple[float, float]] = []

    # -- reads --

    @property
    def enabled(self) -> bool:
        from kiro_crew import limits_off

        return not limits_off.lifted(limits_off.AGENT_BUDGET)

    @property
    def in_use(self) -> float:
        """The sum of the held slots' weights, overdraft aside."""
        return self._in_use

    @property
    def lean_held(self) -> int:
        """Held keys weighing :data:`LEAN_WEIGHT`."""
        return self._lean_held

    @property
    def overdrawn(self) -> int:
        return sum(1 for held in self._held.values() if held.overdraft)

    def holds(self, key: str) -> bool:
        return canonical_key(key) in self._held

    def is_person(self, key: str) -> bool:
        """Whether *key* holds or waits for its slot as a person's turn."""
        return canonical_key(key) in self._person_keys

    def throttle_held(self) -> bool:
        """Whether a fresh throttle holds new agent turns back now."""
        return self._clock() < self._throttle_until

    @property
    def agent_in_flight(self) -> int:
        """Agent turns holding a slot or a borrowed one, less those asleep before a
        retry or parked in a tool call: what the learned cap counts."""
        self._sweep_parked()
        return self._agents

    @property
    def parked(self) -> int:
        """Agent turns parked in a tool call (:meth:`note_in_tool`)."""
        self._sweep_parked()
        return self._parked

    def founding_room_mb(self) -> float | None:
        """The live room an engine founding may take, in MB: the width less what is held
        (``None`` while off or with no free reading). Session claims and foundings draw on
        this one room: a founding narrows the width (:meth:`note_founding`)."""
        if not self.enabled or self._limit is None or self._free_read < 0:
            return None
        return (self.limit() - self.in_use) * SESSION_COST_MB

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
    def learned_cap(self) -> int | None:
        """The learned cap on agent turns, or ``None`` while none is learned."""
        return self._learned.cap if self._learned is not None else None

    def learned_cap_state(self) -> dict[str, Any]:
        """The learned cap for status reads: counts only."""
        state: dict[str, Any] = {
            "cap": None,
            "agent_in_flight": self.agent_in_flight,
            "parked": self._parked,
            "park_unknown_keys": self._park_unknown,
        }
        if self._learned is not None:
            state.update(self._learned.state(self._clock()))
        return state

    def state(self) -> dict[str, Any]:
        """A snapshot for status reads: counts only, never a key."""
        return {
            "limit": self._limit,
            "in_use": self.in_use,
            "active_keys": len(self._held),
            "waiting": len(self._waiters),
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
        learned = self._learned
        if learned is not None and learned.cap is not None and self._cap_on():
            return None, "learned_cap"
        if self.throttle_held():
            return 0, "throttle"
        if self._waiters:
            return 0, "width"
        limit, used, fit = self._limit or 0.0, self.in_use, 0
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

        Read on the loop: a few ``/proc`` and cgroup files, which a thread hop
        would cost more than, and an admission that fits must not yield.
        """
        now = time.monotonic()
        if self._limit is None or now - self._limit_at > LIMIT_TTL_SECS:
            from kiro_crew import limits_off, platform_compat

            lifted = self._memory_lifted()
            machine = self._machine = self._read_machine()
            # A Mac's reading is never taken (module doc).
            free = NOT_READ if platform_compat.IS_MACOS else self._read_free()
            if free >= 0:
                free = self._less_warm(free, now)
            self._free_read = free
            width: float
            if free < 0 and (lifted or platform_compat.IS_MACOS):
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
            self._limit = max(self._floor, width)
            self._limit_at = now
        return self._limit

    # -- writes --

    def note_parent(self, key: str, parent: str) -> None:
        """Record that *key*'s work runs under *parent*'s (a sub-agent of a chat)."""
        if not self.enabled:
            return
        key, parent = canonical_key(key), canonical_key(parent)
        if key and parent and key != parent:
            self._parents[key] = parent
            if len(self._parents) > _MAX_PARENTS:
                self._parents.pop(next(iter(self._parents)))

    def note_throttle(
        self,
        *,
        key: str = "",
        per_account: bool = False,
        retry_after: float | None = None,
        account: str = "",
    ) -> None:
        """The model account throttled a turn (*key*'s, when known).

        A *per_account* rate throttle, while the learned cap is on, lowers that cap
        and holds nothing: agent work past the cap waits for running turns to end.
        Any other throttle holds new agent turns for *retry_after* seconds when the
        server sent one (at most :data:`RETRY_AFTER_HOLD_MAX_SECS`), else for
        :data:`THROTTLE_HOLD_SECS`. While held, only a person's turn, a conductor's,
        or a child its parent lends a slot to starts; the line then moves on its own.
        *account* names the sign-in the throttled turn ran under (``""``: the
        gateway's own); the cap starts over when it changes.
        """
        if not self.enabled:
            return
        self._width().note_throttle(self._clock())
        if per_account and self._cap_on():
            key = canonical_key(key) if key else ""
            if key and key in self._person_keys:
                self._pause_until = self._clock() + PERSON_PAUSE_SECS
                self._paused_for, self._pause_granted = key, False
                self._cap().note_person_throttle(
                    agents=self.agent_in_flight, account=account, now=self._clock()
                )
                return
            held = self._held.get(key) if key else None
            own = held is not None and held.counts
            self._cap().note_throttle(
                others=self.agent_in_flight - int(own),
                own=own,
                account=account,
                now=self._clock(),
            )
            return
        hold = THROTTLE_HOLD_SECS
        if retry_after is not None:
            hold = min(max(0.0, float(retry_after)), RETRY_AFTER_HOLD_MAX_SECS)
        until = self._clock() + hold
        if until <= self._throttle_until:
            return  # an earlier, longer hold already covers it
        self._throttle_until = until
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._hold_handle is not None:
            self._hold_handle.cancel()
        self._hold_handle = loop.call_later(hold, self._hold_over)

    def learns_cap(self) -> bool:
        """Whether a per-account rate throttle teaches the learned cap now."""
        return self.enabled and self._cap_on()

    def _cap_on(self) -> bool:
        """The learned cap on (runtime fabric on, covered harness), re-read once a second:
        the line asks it for every waiter it walks."""
        now = self._clock()
        if now - self._cap_on_at >= 1.0:
            if self._cap_enabled is not None:
                self._cap_on_value = bool(self._cap_enabled())
            else:
                from kiro_crew.learned_throttle_cap import enabled_now

                self._cap_on_value = enabled_now()
            self._cap_on_at = now
        return self._cap_on_value

    def _cap(self) -> LearnedCap:
        if self._learned is None:
            from kiro_crew.learned_throttle_cap import LearnedCap

            self._learned = LearnedCap()
        return self._learned

    def _capped(self, priority: int) -> bool:
        """Whether the learned cap keeps agent work of *priority* waiting now."""
        learned = self._learned
        if priority < PRIORITY_PERSON_CHILD or learned is None or learned.cap is None:
            return False
        if not self._cap_on():
            return False
        # A person's turn opens a stream on the same account: agent work runs one
        # place below the cap, so a person always finds one free.
        if self.agent_in_flight < max(1, learned.cap - 1) and not self._resumers:
            return False
        learned.note_pressed(self._clock())
        return True

    def _width(self) -> StartWidth:
        if self._start_width is None:
            from kiro_crew.learned_throttle_cap import StartWidth

            self._start_width = StartWidth()
        return self._start_width

    def _agents_full(self) -> bool:
        """Whether one more agent turn would pass the learned cap now, or with none
        learned the start width."""
        if not self._cap_on():
            return False
        learned = self._learned
        if learned is None or learned.cap is None:
            width = self._width().width(self.agent_in_flight, self._clock())
            return width is not None and self._held_kind_agents >= width
        if self.agent_in_flight < max(1, learned.cap - 1):
            return False
        learned.note_pressed(self._clock(), admitted=True)
        return True

    @contextlib.asynccontextmanager
    async def off_cap(self, key: str) -> AsyncIterator[None]:
        """Around an agent turn's sleep before its own retry: no model call is in
        flight, so it stops counting against the learned cap, keeping its slot and
        its session; when the sleep ends it passes the cap again, ahead of new work.
        With no learned cap it changes nothing."""
        key = canonical_key(key) if key else ""
        held = self._held.get(key) if key else None
        if held is None or not held.agent or held.retrying or self.learned_cap is None:
            yield
            return
        self._recount(held, retrying=True)
        self._wake()
        try:
            yield
        except BaseException:
            self._count_again(key)
            raise
        self._sweep_parked()  # read the park this sleep may have reached
        if held.parked or not self._agents_full():
            self._count_again(key)
            return
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        self._resumers.append((key, future))
        self._arm_recheck(loop)
        try:
            await future
        except BaseException:
            if (key, future) in self._resumers:
                self._resumers.remove((key, future))
                self._disarm_recheck_if_idle()
            self._count_again(key)
            raise

    def could_take(self, key: str) -> bool:
        """Whether :meth:`takes_return` could take *key*'s return now. Memory only."""
        held = self._held.get(canonical_key(key)) if key else None
        return held is not None and held.agent and held.returned and not held.retrying

    def takes_return(self, key: str) -> "asyncio.Future[None] | None":
        """Hold *key*'s agent turn back from a park while there is no room for it:
        the future its engine's ``postToolUse`` hooks answer waits on (with
        :meth:`await_return`), first in, first out with :meth:`off_cap`'s, except that
        a person's own sub-agent's return (the class its claim was made in, which its
        spawn latched) goes before every other held return; ``None`` answers now. A
        person's and a conductor's turns are no agent turns."""
        key = canonical_key(key) if key else ""
        if not self.could_take(key):
            return None
        held = self._held[key]
        held.returned = False
        self._recount(held, retrying=True)
        held.held_kind = True  # not counted while it waits; counted from its release on
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        if not any(waiting in self._returns for _key, waiting in self._resumers):
            self._line_moved_at = self._clock()  # the first return hold starts the count
        self._resumers.append((key, future))
        if key in self._person_children:
            # A person's own sub-agent's return goes first among held returns, behind
            # the ones of the same kind held before it: the held returns of other
            # turns each move one return place back, and every other entry (an
            # off_cap waiter) keeps its place, so nothing else waits longer.
            places = [i for i, (k, f) in enumerate(self._resumers) if f in self._returns]
            places = [i for i in places if self._resumers[i][0] not in self._person_children]
            moved = [self._resumers[-1]] + [self._resumers[i] for i in places]
            for at, entry in zip(places + [len(self._resumers) - 1], moved):
                self._resumers[at] = entry
        self._returns.add(future)
        self._wake()  # behind any turn already waiting, never ahead of it
        if future.done():
            return None
        self._arm_recheck(loop)
        return future

    async def await_return(self, key: str, future: "asyncio.Future[None]") -> None:
        """Wait out :meth:`takes_return`'s *future*. Each wait lasts until the line
        would count as stuck (:data:`RETURN_HOLD_MAX_SECS` with nobody let go), and
        then :meth:`_wake` lets the front return hold go: one per bound, never more.
        A cancel (Stop, close, shutdown) lets the turn count again."""
        try:
            while not future.done():
                left = self._line_moved_at + RETURN_HOLD_MAX_SECS - self._clock()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(future), max(left, 0.0))
                self._wake()
        finally:
            self.drop_return(key, future)

    def drop_return(self, key: str, future: "asyncio.Future[None]") -> None:
        """End :meth:`takes_return`'s hold on *key* now, if it still waits."""
        key = canonical_key(key) if key else ""
        if (key, future) in self._resumers:
            self._resumers.remove((key, future))
            self._disarm_recheck_if_idle()
            self._count_again(key)

    def _count_again(self, key: str) -> None:
        """*key*'s retry sleep is over: it counts again unless it is parked."""
        held = self._held.get(key)
        if held is not None:
            self._recount(held, retrying=False)
            self._width().note(self.agent_in_flight, self._clock())

    def _recount(
        self, held: _Held, *, retrying: bool | None = None, parked: bool | None = None
    ) -> None:
        """Set *held*'s retry and park state and move the counts to match: the one
        place a held turn's state changes how many the learned cap counts."""
        was_counted, was_parked = held.counts, held.parked
        if retrying is not None:
            held.retrying = retrying
        if parked is not None:
            held.parked = parked
        self._agents += int(held.counts) - int(was_counted)
        self._held_kind_agents += (int(held.counts) - int(was_counted)) * held.held_kind
        self._parked += int(held.parked) - int(was_parked)

    def note_in_tool(self, key: str, parkable: bool, *, restart: bool = False) -> None:
        """What *key*'s turn is doing: whether every tool call it has open is one in
        which no model call of the turn runs (*parkable*), as its session sees it.

        An agent turn parkable for :data:`PARK_SECS` stops counting against the
        learned cap the next time the line reads the count; it counts again the
        moment it is not parkable, which nothing can delay: its engine sends the
        next model request as soon as the call's result is in. *restart*: the model
        just ran or may run next (a call dispatched, or one ended with others still
        open), so the parkable time starts again. Tracked while
        the learned cap is on, cap learned or not; a person's and a
        conductor's turns are no agent turns and are never touched. A parkable report naming a key that holds no
        slot is counted (``learned_cap_state()["park_unknown_keys"]``) and changes
        nothing.
        """
        key = canonical_key(key) if key else ""
        held = self._held.get(key) if key else None
        self._sweep_parked()  # a park nobody read yet is still a park
        if not parkable or restart:
            self._in_tool.pop(key, None)
            if held is not None:
                held.returned = held.parked
            if held is not None and held.parked:
                self._recount(held, parked=False)
                self._width().note(self.agent_in_flight, self._clock())
            if not parkable:
                return
        if not self.enabled or not self._cap_on():
            return
        if held is None:
            # No key: a ``_bg`` one-liner's handle, which holds no slot by design.
            self._park_unknown += int(bool(key))
            return
        if held.agent and not held.parked and key not in self._in_tool:
            self._in_tool[key] = self._clock()

    def _sweep_parked(self) -> None:
        """Park the turns whose calls have been parkable for :data:`PARK_SECS`."""
        if not self._in_tool:
            return
        cut = self._clock() - PARK_SECS
        while self._in_tool:
            key, since = next(iter(self._in_tool.items()))
            if since > cut:
                return
            del self._in_tool[key]
            held = self._held.get(key)
            if held is not None and held.agent:
                self._recount(held, parked=True)

    def _hold_over(self) -> None:
        self._hold_handle = None
        self._wake()

    def _held_back(self, priority: int, key: str = "") -> bool:
        # A top-up's placeholder (weigh_whole) is no model turn: the learned cap skips it.
        return priority > PRIORITY_CONDUCTOR and (
            self.throttle_held() or (not key.endswith(_WHOLE_ROOM) and self._capped(priority))
        )

    def _fairest(self, index: int) -> int:
        """The waiter to admit instead of ``self._waiters[index]``: of the waiters of
        its class from there on, the one whose share holds the fewest slots."""
        head = self._waiters[index]
        if head.share is None:
            return index
        held: dict[str, int] = {}
        for key, share in self._share_of.items():
            if key in self._held:
                held[share] = held.get(share, 0) + 1
        best, best_count = index, held.get(head.share, 0)
        for at in range(index + 1, len(self._waiters)):
            waiter = self._waiters[at]
            if waiter.priority != head.priority:
                break
            if waiter.future.done() or waiter.share is None or waiter.key in self._held:
                continue
            count = held.get(waiter.share, 0)
            if count < best_count:
                best, best_count = at, count
        return best

    async def acquire(
        self,
        key: str,
        *,
        priority: int = PRIORITY_BACKGROUND,
        share: str | None = None,
        lean: bool = False,
        own_engine: "OwnEngine" = False,
    ) -> None:
        """Hold *key*'s slot (or count another claim on it), waiting in line if full.

        *share* names the conductor whose work this is: within one class, the
        share holding the fewest slots is served first. *lean*: the claim's record
        read lean (``worker_mcp_selection.record_price``), so its slot may weigh
        :data:`LEAN_WEIGHT` (module doc). *own_engine*: the placement keeps the claim's
        session on an engine of its own, so its slot weighs :data:`OWN_ENGINE_WEIGHT`;
        a callable is asked each time the claim is weighed, so a claim is priced when it
        is granted (:func:`_engine`).
        """
        await self.reserve(key, 1, priority=priority, share=share, lean=lean, own_engine=own_engine)

    async def reserve(
        self,
        key: str,
        slots: int,
        *,
        priority: int = PRIORITY_BACKGROUND,
        share: str | None = None,
        lean: bool = False,
        own_engine: "OwnEngine" = False,
    ) -> None:
        """Hold up to *slots* slots for *key*: what is free when one is, at least one."""
        key = canonical_key(key)
        if not self.enabled or not key:
            return
        # Lean prices one slot: a person's claim and a reserve of more weigh whole slots.
        lean = lean and priority != PRIORITY_PERSON and slots == 1
        own_engine = own_engine if priority != PRIORITY_PERSON and slots == 1 else False
        if priority == PRIORITY_PERSON:  # also on a key background work holds
            self._person_keys.add(key)
        if self._claim_again(key):
            return
        if priority == PRIORITY_PERSON_CHILD:
            self._person_children.add(key)
        if share:
            self._share_of[key] = share
        parent = self._parent_of(key)
        if parent is not None and self._lend(key, parent, own_engine):
            return
        limit = self.limit()
        if lean:
            self._read_shares()
        weight = self._weight(lean, own_engine)
        slots = max(1, min(slots, int(limit)))
        if parent is not None:
            priority = min(priority, PRIORITY_CHILD)
        if not self._waiters and self._learned is not None:
            if self._learned.maybe_lift(self._clock()) and self._resumers:
                self._wake()  # a lifted cap holds no turn back from its retry
        if not self._waiters and self._fits(weight, limit) and not self._held_back(priority, key):
            room = max(1, int((limit - self.in_use) / weight))
            held = _Held(min(slots, room), weight=weight, agent=_is_agent(priority))
            self._grant(key, _priced(held, own_engine))
            return
        if priority == PRIORITY_PERSON and self._may_overdraw():
            self._grant(key, _Held(1, overdraft=True))
            return
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        waiter = _Waiter(
            priority, next(self._seq), key, slots, parent, future, self._clock(), share, lean
        )
        waiter.own_engine = own_engine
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
                len(self._waiters),
                self.in_use,
                self._lean_held,
                self._holder(),
            )
            self._arm_recheck(loop)
        try:
            await future
        except BaseException:
            if waiter in self._waiters:
                self._waiters.remove(waiter)
                if key not in self._held:
                    self._person_keys.discard(key)
                    self._person_children.discard(key)
                    self._share_of.pop(key, None)
            elif future.done() and not future.cancelled():
                self.release(key)  # granted just as it was cancelled: give it back
            raise

    def take_now(self, key: str) -> None:
        """Count a claim on *key* without waiting, one slot over a full budget if need be."""
        key = canonical_key(key)
        if not self.enabled or not key or self._claim_again(key):
            return
        self._grant(key, _Held(1))

    def release(self, key: str) -> None:
        """End one claim on *key*; its slot goes back once its last claim ends."""
        key = canonical_key(key)
        if key in self._given_back:
            # This holder's claim was already given back (:meth:`give_back`).
            self._given_back.discard(key)
            return
        held = self._held.get(key)
        if held is None:
            return
        held.claims -= 1
        if held.claims <= 0:
            self._forget(key)

    async def weigh_whole(self, key: str, paused: Callable[[bool], object], bound: float) -> None:
        """Weigh *key*'s claim as one whole slot of its own: its session now takes an engine of
        its own. A lean slot is raised to whole; a borrower stops borrowing, and the slot it
        borrowed is its lender's again.

        The claim keeps its slot, claims and parent. Room for the rest is waited for in line
        as a child, under a key of its own that borrows from nobody, for at most *bound*
        seconds (``paused(True)`` / ``paused(False)`` around the wait), then taken over the
        limit if need be, as :meth:`take_now` takes one: a run already admitted is never
        ended for room. The placeholder goes without a release, so the learned cap counts no
        turn as ended. A whole slot of its own, or an unheld key, is left as it is.
        """
        key = canonical_key(key)
        held = self._held.get(key)
        if held is None or (held.weight >= 1.0 if held.slots else held.lender is None):
            return
        room = f"{key}{_WHOLE_ROOM}"
        paused(True)
        try:
            await asyncio.wait_for(self.reserve(room, 1, priority=PRIORITY_CHILD), bound)
        except asyncio.TimeoutError:
            pass  # bounded: the whole slot is then taken over the limit
        finally:
            paused(False)
        if (placeholder := self._pop_held(room, into=key)) is not None:
            self._in_use -= placeholder.slots * placeholder.weight
            self._agents -= int(placeholder.counts)
        if self._held.get(key) is held and held.weight < 1.0:
            self._in_use += held.slots * (1.0 - held.weight)
            held.weight, self._lean_held = 1.0, self._lean_held - 1
        elif self._held.get(key) is held and held.lender is not None:
            self._unlend(key, held.lender)
            self._in_use += 1.0
            held.slots, held.lender = 1, None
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

    def _weight(self, lean: bool, own_engine: "OwnEngine" = False) -> float:
        """What a claim's slot weighs now: :data:`OWN_ENGINE_WEIGHT` for an own-engine
        claim, :data:`LEAN_WEIGHT` for a lean claim while a free reading stands behind
        the limit and it fits under the lean line (:data:`PERSON_BURST_SLOTS` short of
        it), else the price's ``floor`` (:data:`EVERY_SERVER_WEIGHT` for a claim that
        keeps every server), else one slot."""
        if _engine(own_engine):
            return OWN_ENGINE_WEIGHT
        if (
            lean
            and self._lean_priced
            and self._shares_now
            and self.in_use + LEAN_WEIGHT <= self._lean_limit
        ):
            return LEAN_WEIGHT
        return float(getattr(own_engine, "floor", 1.0))

    def _fits(self, weight: float, limit: float) -> bool:
        """Whether one more slot of *weight* fits *limit*, or :meth:`_line` for a heavy one."""
        return self.in_use + weight <= self._line(weight, limit)

    def _line(self, weight: float, limit: float) -> float:
        """A heavy claim fits the lean line, floored at half *limit*, MIN_SLOTS and its weight."""
        if weight <= 1.0 or not self._lean_priced:
            return limit
        return min(limit, max(self._lean_limit, limit // 2, MIN_SLOTS, weight))

    def _claim_again(self, key: str) -> bool:
        # Another claim on a held key: its slot keeps the weight it was granted.
        held = self._held.get(key)
        if held is None:
            return False
        held.claims += 1
        return True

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

    def _lend(self, key: str, parent: str, price: "OwnEngine" = False) -> bool:
        """Lend *parent*'s slot to *key*. A claim main prices (``main_price``) is charged its
        whole price here, the lent seat being part of it: one slot weighing the rest, which
        nothing tops up later. Its line may stand over the limit by that rest, so a chain of
        parents stays live."""
        if not self._can_lend(parent):
            return False
        self._lent.setdefault(parent, set()).add(key)
        rest = price.floor - 1.0 if isinstance(price, _MainPrice) else 0.0
        slots, weight = (1, rest) if rest >= 1.0 else (0, 1.0)
        self._grant(key, _Held(slots, weight=weight, lender=parent, agent=True))
        return True

    def _grant(self, key: str, held: _Held) -> None:
        if held.counts:
            self._agents += 1
            self._width().note(self.agent_in_flight, self._clock())
        self._pause_granted = self._pause_granted or key == self._paused_for
        if not held.overdraft:
            self._in_use += held.slots * held.weight
        if held.weight < 1.0:
            self._lean_held += 1
        self._held[key] = held
        if held.slots:
            self._warm[key] = (time.monotonic(), held.slots * held.weight * SESSION_COST_MB)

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
        self._in_tool.pop(key, None)
        if not held.overdraft:
            self._in_use -= held.slots * held.weight
        if held.weight < 1.0:
            self._lean_held -= 1
        self._parked -= int(held.parked)
        if held.counts:
            self._agents -= 1
            self._held_kind_agents -= held.held_kind
            if self._learned is not None:
                self._learned.note_ended(self._clock())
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
        if key == self._paused_for and self._pause_granted:
            self._pause_until = 0.0  # that person's retry ran: releases go on
        for item in [r for r in self._resumers if r[0] == key]:
            self._resumers.remove(item)  # its turn ended: nothing left to hold
            if not item[1].done():
                item[1].set_result(None)
        self._wake()

    def _arm_recheck(self, loop: asyncio.AbstractEventLoop) -> None:
        """Re-read the limit after its cache age while anyone waits.

        A full budget whose holders all wait on their own queued work releases
        nothing, so without this a limit that grew (memory freed) would never be
        seen and the line would never move. It also runs while an admitted turn
        waits on the learned cap after its retry sleep: the cap's lift is due on
        time alone, and nothing else may ask for a place to check it.
        """
        if self._recheck_handle is None and (self._waiters or self._resumers):
            delay = max(LIMIT_TTL_SECS, _RECHECK_MIN_SECS)
            self._recheck_handle = loop.call_later(delay, self._recheck, loop)

    def _recheck(self, loop: asyncio.AbstractEventLoop) -> None:
        self._recheck_handle = None
        if self._learned is not None:
            # Time alone can earn the cap's next step, or lift it, while its line waits.
            self._learned.maybe_increase(self._clock())
            self._learned.maybe_lift(self._clock())
        self._wake()
        if self._waiters and self._clock() >= self._next_wait_log:
            self._next_wait_log = self._clock() + WAIT_LOG_SECS
            logger.info("agent budget: %d waiting, held by %s", len(self._waiters), self._holder())
        self._arm_recheck(loop)

    def _holder(self) -> str:
        """What holds the line back now, read without noting a press on the cap."""
        cap, flying = self.learned_cap, self.agent_in_flight
        if cap is not None and self._cap_on() and flying >= max(1, cap - 1):
            return f"learned cap {cap} with {flying} in flight"
        return "a throttle hold" if self.throttle_held() else "the width"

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
        index = 0
        # The line let nobody go for a bound: its front return hold goes, once, even
        # in a person's pause.
        stuck = self._clock() - self._line_moved_at >= RETURN_HOLD_MAX_SECS
        while index < len(self._resumers):
            key, future = self._resumers[index]
            is_return = future in self._returns
            if is_return and not stuck and self._clock() < self._pause_until:
                index += 1  # a person's retry first; off_cap's waiters do not wait on it
                continue
            if self._agents_full() and not (stuck and is_return):
                if not stuck:
                    break
                index += 1  # a stuck line walks past off_cap waiters to its front hold
                continue
            stuck = False
            self._line_moved_at = self._clock()
            del self._resumers[index]
            self._count_again(key)  # also when a cancel or the bound ended it first
            if not future.done():
                future.set_result(None)
        if not self._waiters:
            self._disarm_recheck_if_idle()
            return
        self._promote_aged()
        limit = self.limit()
        self._read_shares()
        index, ahead = 0, 0.0
        while index < len(self._waiters):
            waiter = self._waiters[index]
            if waiter.future.done():
                self._waiters.pop(index)
                continue
            if waiter.key in self._held:
                self._waiters.pop(index)
                self._held[waiter.key].claims += 1
                waiter.future.set_result(None)
                continue
            parent = waiter.parent
            if parent is not None and self._lend(waiter.key, parent, waiter.own_engine):
                self._waiters.pop(index)
                waiter.future.set_result(None)
                continue
            if self._held_back(waiter.priority, waiter.key):
                # A fresh throttle: agent work waits, a person behind it may pass.
                index += 1
                continue
            # The price is asked only when the claim could fit at a slot: an engine
            # weighs more, so a full budget asks no waiter's price.
            weight = self._weight(waiter.lean)
            if self._fits(weight, limit):
                weight = self._weight(waiter.lean, waiter.own_engine)
            if not self._fits(weight, limit) or (ahead and weight > 1.0):
                if (
                    waiter.priority == PRIORITY_PERSON
                    and index == 0
                    and self.overdrawn < PERSON_OVERDRAFT
                ):
                    self._waiters.pop(0)
                    self._grant(waiter.key, _Held(1, overdraft=True))
                    waiter.future.set_result(None)
                    continue
                # Full: only a later child its parent can carry may pass the head,
                # so the line keeps its order for everyone else.
                if not 0 < self._machine < weight:  # above the machine it never fits: holds nobody
                    ahead = max(ahead, weight)
                index += 1
                continue
            if ahead and self.in_use + ahead > limit:
                return
            chosen = self._fairest(index)
            if chosen != index:
                # The fairest share's claim weighs more than the room left; the one
                # that fits is served, so a lean head is never held by a heavier pick.
                other = self._weight(self._waiters[chosen].lean, self._waiters[chosen].own_engine)
                ok = self._fits(other, limit) and not (ahead and other > 1.0)
                chosen, weight = (chosen, other) if ok else (index, weight)
            waiter = self._waiters.pop(chosen)
            room = max(1, int((limit - self.in_use) / weight))
            held = _Held(min(waiter.slots, room), weight=weight, agent=_is_agent(waiter.priority))
            self._grant(waiter.key, _priced(held, waiter.own_engine))
            waiter.future.set_result(None)

    def _disarm_recheck_if_idle(self) -> None:
        if self._recheck_handle is not None and not self._waiters and not self._resumers:
            self._recheck_handle.cancel()
            self._recheck_handle = None

    def _reset_for_tests(self) -> None:
        if self._recheck_handle is not None:
            self._recheck_handle.cancel()
            self._recheck_handle = None
        if self._hold_handle is not None:
            self._hold_handle.cancel()
            self._hold_handle = None
        self._throttle_until = 0.0
        self._learned = None
        self._start_width = None
        self._pause_until, self._paused_for, self._pause_granted = 0.0, "", False
        self._agents = self._held_kind_agents = 0
        self._parked = 0
        self._in_tool.clear()
        self._park_unknown = 0
        for _key, future in self._resumers:
            if not future.done():
                future.cancel()
        self._resumers.clear()
        self._cap_on_at = float("-inf")
        self._person_keys.clear()
        self._person_children.clear()
        self._share_of.clear()
        for waiter in self._waiters:
            if not waiter.future.done():
                waiter.future.cancel()
        self._limit = None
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


def _is_agent(priority: int) -> bool:
    """Whether a turn of *priority* is agent work the learned cap counts."""
    return priority >= PRIORITY_PERSON_CHILD


#: The gateway's one budget.
AGENT_BUDGET = AgentBudget()


@contextlib.asynccontextmanager
async def hold(
    key: str,
    *,
    parent: str = "",
    priority: int = PRIORITY_CHILD,
    lean: "bool | Callable[[], Awaitable[bool]]" = False,
    own_engine: "OwnEngine" = False,
) -> AsyncIterator[None]:
    """Hold *key*'s slot for the block, as *parent*'s child when one is named; *lean*
    may be an async callable, awaited only while the budget runs. Disabled: yields at
    once and calls nothing. Fabric-only: main's path reads the switch first."""
    if not AGENT_BUDGET.enabled:
        yield
        return
    if parent:
        AGENT_BUDGET.note_parent(key, parent)
    lean = lean if isinstance(lean, bool) else await lean()
    await AGENT_BUDGET.acquire(key, priority=priority, lean=lean, own_engine=own_engine)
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


# This module is the facade of the agent budget's family: ``agent_budget_price`` owns what
# one session or claim costs, and every name is still reached here. A write through this
# module (``monkeypatch.setattr``, ``mock.patch``) reaches every member holding the name
# (:mod:`kiro_crew._facade_mirror`); the owner never imports this module at run time.
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = ("kiro_crew.agent_budget_price",)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
