"""What the runtime fabric lets background work take from the host and the model account.

Two answers, one owner (:class:`EngineCapacity`), read by the agent budget
(:mod:`kiro_crew.agent_budget`), the lease table and the spawn gate:

* **The floor.** The few slots background work gets, and the one engine a key with none may
  found, however little memory is left: :data:`MIN_SLOTS`. It is 0 while the available
  reading is at or below main's own danger line (``resource_status.resolve_memory_lines``,
  read, never copied): there no background claim is granted past the slots held at the
  reading, no background start founds an engine, and a sub-agent's spawn meets main's
  memory floor again. A person's turn and a conductor's own keep what they had. A claim
  that waited :data:`LOW_HOLD_SECS` meets the ordinary limit, floor included, so a host
  that lives below the line is slow, never stuck. macOS takes no available reading here
  and keeps its floor.
* **The throttles.** What an account's throttle holds back (:class:`ThrottleState`: the
  learned cap, the timed hold, the turns waiting to come back), one state per sign-in and
  harness (:class:`ThrottleKey`), so one account's throttle neither holds nor clears
  another's. A throttle that names no account is the service's and holds every account on
  its harness; work whose account is unknown is held by any account's (:meth:`ThrottleKey.meets`).

:class:`ThrottleLine` is the half of :class:`~kiro_crew.agent_budget.AgentBudget` that reads
and moves those states.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable

from kiro_crew import cron_wake_fabric
from kiro_crew.messaging.link import canonical_key

if TYPE_CHECKING:
    from kiro_crew.agent_budget_records import _Held
    from kiro_crew.learned_throttle_cap import LearnedCap, StartWidth

logger = logging.getLogger("kiro_crew.agent_budget")  # one log for the family

#: The slots background work keeps on a host with no room, above main's danger line.
MIN_SLOTS = 4
#: How old a memory reading may be before it is taken again.
LIMIT_TTL_SECS = 30.0
#: How old a reading a claim may still be granted on: the age plus the line's own recheck.
STALE_SECS = 2 * LIMIT_TTL_SECS
#: The longest a claim waits for a reading: far past a read of ``/proc``, and all a person's
#: message can lose to a stalled probe on the thread the readings share.
READING_WAIT_SECS = 2.0
#: How long the danger line holds one background claim back before it meets the ordinary
#: limit: the lease table's own bound on a start with no engine
#: (``FLOOR_HOLD_READINGS`` readings, pinned equal by a test).
LOW_HOLD_SECS = 40 * LIMIT_TTL_SECS

#: Wait-line classes, lowest first.
PRIORITY_PERSON = 0
#: A conductor's own turns: its wakes from worker reports, its patrol cycles
#: (``turn_class``). After a person's, before its workers', so a fleet's turns never
#: queue ahead of the conductor that has to read them.
PRIORITY_CONDUCTOR = 1
#: A sub-agent a person's own turn spawned, depth 1 (``agent_budget.person_child``): ahead
#: of every other child and of aged background work, behind a conductor's own turns.
PRIORITY_PERSON_CHILD = 2
#: A sub-agent whose parent holds a slot when it joins the line: ahead of every other child
#: and of aged background work, because the parent's slot frees only once its turn ends, and
#: that turn may wait for this one. A lean parent has no slot to lend it.
PRIORITY_RUNNING_CHILD = 3
PRIORITY_CHILD = 4
PRIORITY_BACKGROUND = 5

#: How long no new agent turn starts after a throttle that does not teach the learned
#: cap and names no retry-after (:meth:`ThrottleLine.note_throttle`). A person's turn
#: still starts. On a test host, 32 sub-agents kept the account
#: throttled and a person's first reply took 20-63 s; turns already running keep running.
THROTTLE_HOLD_SECS = 30.0
#: The longest hold a server's retry-after buys: the longest one transient retry
#: waits (``backend_errors.TRANSIENT_DELAY_CAP``).
RETRY_AFTER_HOLD_MAX_SECS = 60.0
#: How long every open tool call of an agent turn stays parkable before the turn
#: stops counting against the learned cap (:meth:`ThrottleLine.note_in_tool`): the
#: cap's own clean window (``adaptive.policy.DEFAULT_INCREASE_CLEAN_SECS``, pinned
#: equal by a test), so a turn between two quick calls still counts. A literal: the
#: gateway's boot imports this module and must not load ``kiro_crew.adaptive``.
PARK_SECS = 30.0
#: The longest a person's throttled turn waits before it is sent again: one engine
#: attempt (``THROTTLE_RETRY_BASE_DELAY``), never the cooldown agent turns share.
PERSON_THROTTLE_DELAY_SECS = 6.0
#: The longest a parked turn coming back is held (:meth:`ThrottleLine.takes_return`):
#: the longest wait of a worker's own automatic resume (``worker_recovery.MAX_DELAY_SECS``).
RETURN_HOLD_MAX_SECS = 600.0
#: The longest a person's throttle pauses those releases: four tries of the
#: person's ladder, each one engine attempt and the :data:`PERSON_THROTTLE_DELAY_SECS`
#: wait (about 6 s each).
PERSON_PAUSE_SECS = 4 * 2 * PERSON_THROTTLE_DELAY_SECS
#: The suffix of :meth:`AgentBudget.weigh_whole`'s placeholder key.
_WHOLE_ROOM = "#whole"
#: Throttle states kept; past it the idle ones go.
_MAX_STATES = 64
_NEVER = float("-inf")


def _is_agent(priority: int) -> bool:
    """Whether a turn of *priority* is agent work the learned cap counts."""
    return priority >= PRIORITY_PERSON_CHILD


def _same_account(one: str, other: str) -> bool:
    """Whether two sign-in stamps may be one account: anything not proven different is.

    ``identity_stamp_mismatch`` is main's proof (a store or vault component non-empty on
    both sides that differs), so a read that lost a component, and a stamp that was never
    taken, group with every account. Two stamps that hold an API key alone are proven
    apart by the key.
    """
    if not one or not other or one == other:
        return True
    from kiro_crew.kiro_prerequisite import _identity_components, identity_stamp_mismatch

    if identity_stamp_mismatch(one, other):
        return False
    parts = (_identity_components(one), _identity_components(other))
    return any(store or vault for store, _key, vault in parts)


@dataclass(frozen=True)
class ThrottleKey:
    """Whose rate limit a turn runs under: the sign-in its process loaded (the spawn
    stamp) and its harness. An empty field is unknown."""

    account: str = ""
    backend: str = ""

    def meets(self, other: "ThrottleKey") -> bool:
        """Whether a throttle on one of the two may be the other's too."""
        if self.backend and other.backend and self.backend != other.backend:
            return False
        return _same_account(self.account, other.account)

    def filled(self, other: "ThrottleKey") -> "ThrottleKey":
        """This key with what it does not know taken from *other*, on one harness."""
        if self.backend and other.backend and self.backend != other.backend:
            return self
        return ThrottleKey(self.account or other.account, self.backend or other.backend)


#: A turn nothing is known about: every throttle may be its own.
ANYONE = ThrottleKey()


@dataclass
class ThrottleState:
    """What the throttles of one :class:`ThrottleKey` hold back."""

    key: ThrottleKey
    #: The cap its per-account throttles taught, once one did.
    learned: "LearnedCap | None" = None
    #: How many returns it lets run at once while no cap is learned.
    start_width: "StartWidth | None" = None
    #: Until when a throttle holds its new agent turns back.
    held_until: float = 0.0
    #: Held agent turns under this key that the learned cap counts (``_Held.counts``),
    #: and those of a kind the return gate holds. Moved only by :meth:`ThrottleLine._count`.
    agents: int = 0
    held_kind_agents: int = 0
    #: Agent turns back from a retry sleep or a park, waiting for room: (key, future).
    resumers: "list[tuple[str, asyncio.Future[None]]]" = field(default_factory=list)
    #: When the line last let one of them go.
    line_moved_at: float = 0.0
    #: A person's throttle pauses releases until then, or until that person's
    #: retry ran (a grant, then its release).
    pause_until: float = 0.0
    paused_for: str = ""
    pause_granted: bool = False

    @property
    def cap(self) -> int | None:
        return self.learned.cap if self.learned is not None else None

    def idle(self, now: float) -> bool:
        """Whether forgetting it changes nothing but a learned width."""
        waits = self.resumers or self.agents or self.held_kind_agents
        return not waits and self.cap is None and now >= max(self.held_until, self.pause_until)


def _read_available_mb() -> float | None:
    """The available memory the budget's own reading takes, in MB; ``None`` when unread."""
    from kiro_crew import limits_off
    from kiro_crew.subagent import _available_memory_gb

    try:
        gb = float(
            _available_memory_gb(measured_only=limits_off.gateway_lifted(limits_off.HOST_MEMORY))
        )
    except Exception:  # noqa: BLE001 - a reader that raised took no reading
        return None
    return None if gb < 0 else gb * 1024


def _read_critical_mb() -> float:
    """Main's danger line in MB (0: off), from the adopted config: no load on the loop."""
    from kiro_crew.config import live
    from kiro_crew.resource_status import resolve_memory_lines

    try:
        return float(resolve_memory_lines(live.adopted())[1]) * 1024
    except Exception:  # noqa: BLE001 - an unreadable line holds nothing back
        return 0.0


class EngineCapacity:
    """The floor and the throttles. One per :class:`~kiro_crew.agent_budget.AgentBudget`."""

    def __init__(
        self,
        read_available_mb: Callable[[], float | None] = _read_available_mb,
        read_critical_mb: Callable[[], float] = _read_critical_mb,
    ) -> None:
        self._read_available_mb = read_available_mb
        self._read_critical_mb = read_critical_mb
        self._low = False
        self.states: dict[ThrottleKey, ThrottleState] = {}

    # -- the floor --

    @staticmethod
    def floor(avail_mb: float | None, critical_mb: float) -> int:
        """The slots background work keeps with *avail_mb* available: none at or below
        *critical_mb*, main's danger line (its ``_classify`` calls the line itself
        critical). An unread host and a line turned off (0) keep :data:`MIN_SLOTS`."""
        if avail_mb is not None and 0 < critical_mb and avail_mb <= critical_mb:
            return 0
        return MIN_SLOTS

    def below_line(self) -> bool:
        """Whether the host is below main's danger line, read now: blocking, so asked
        only on a thread, by the budget's own reading (``AgentBudget._measure``) and the
        warm spares' watch (``runtime_spare._look_at_memory``); every other reader takes the
        budget's answer (``AgentBudget.below_danger_line``). Never on macOS, whose available
        reading the budget does not trust."""
        from kiro_crew import platform_compat

        if platform_compat.IS_MACOS:
            return False
        critical_mb = self._read_critical_mb()
        low = critical_mb > 0 and not self.floor(self._read_available_mb(), critical_mb)
        if low != self._low:
            logger.info(
                "engine capacity: background floor %d (host memory %s the danger line, %.0f MB)",
                0 if low else MIN_SLOTS,
                "at or below" if low else "above",
                critical_mb,
            )
        self._low = low
        return low

    # -- the throttles --

    def throttle(self, key: ThrottleKey) -> ThrottleState:
        """*key*'s own state, made on first use."""
        state = self.states.get(key)
        if state is None:
            state = self.states[key] = ThrottleState(key)
        return state

    def meeting(self, key: ThrottleKey) -> list[ThrottleState]:
        """Every state whose throttles may be *key*'s."""
        return [state for state in list(self.states.values()) if state.key.meets(key)]

    def in_flight(self, key: ThrottleKey) -> int:
        """Agent turns with a model call possibly in flight under *key*'s limit."""
        return sum(state.agents for state in self.meeting(key))

    def held(self, key: ThrottleKey, now: float) -> bool:
        """Whether a throttle holds new agent turns under *key* back at *now*."""
        return any(now < state.held_until for state in self.meeting(key))

    def throttling(self, now: float) -> bool:
        """Whether any state holds or caps anything at *now*."""
        return any(s.cap is not None or now < s.held_until for s in self.states.values())

    def prune(self, now: float) -> None:
        """Forget idle states once more than :data:`_MAX_STATES` are kept."""
        if len(self.states) > _MAX_STATES:
            self.states = {k: s for k, s in self.states.items() if not s.idle(now)}

    def reset(self) -> None:
        self.states.clear()
        self._low = False


class ThrottleLine:
    """The agent budget's half that reads and moves the throttle states: what a throttle
    teaches, which turns count against it, and who comes back when."""

    #: The budget's own, set by its ``__init__``.
    capacity: EngineCapacity
    _held: "dict[str, _Held]"
    _person_keys: set[str]
    _person_children: set[str]
    _clock: Callable[[], float]

    if TYPE_CHECKING:

        @property
        def enabled(self) -> bool: ...

        def _wake(self) -> None: ...

        def _arm_recheck(self, loop: asyncio.AbstractEventLoop) -> None: ...

        def _disarm_recheck_if_idle(self) -> None: ...

    def _init_throttles(self, cap_enabled: Callable[[], bool] | None) -> None:
        #: Whether a per-account throttle teaches the learned cap
        #: (``learned_throttle_cap.enabled_now`` when not given).
        self._cap_enabled = cap_enabled
        #: The switch's last reading and when (``clock``), re-read at most each second.
        self._cap_on_at = _NEVER
        self._cap_on_value = False
        #: Held agent turns parked in a tool call, kept as a count.
        self._parked = 0
        #: key -> when its open tool calls all turned parkable (``clock``), in that
        #: order; a key leaves when it parks or its calls stop being parkable.
        self._in_tool: dict[str, float] = {}
        #: Parkable reports naming a key that holds no slot (:meth:`note_in_tool`).
        self._park_unknown = 0
        #: The returns :meth:`takes_return` holds: only these wait out a person's pause.
        self._returns: weakref.WeakSet[asyncio.Future[None]] = weakref.WeakSet()
        self._hold_handle: asyncio.TimerHandle | None = None

    def _reset_throttles(self) -> None:
        if self._hold_handle is not None:
            self._hold_handle.cancel()
            self._hold_handle = None
        for _key, future in self._all_resumers():
            if not future.done():
                future.cancel()
        self.capacity.reset()
        self._parked = 0
        self._in_tool.clear()
        self._park_unknown = 0
        self._cap_on_at = _NEVER

    # -- reads --

    def throttle_held(self, who: ThrottleKey = ANYONE) -> bool:
        """Whether a fresh throttle holds new agent turns under *who* back now."""
        return self.capacity.held(who, self._clock())

    def throttling(self) -> bool:
        """Whether whose limit a new agent turn runs under matters now."""
        return self.capacity.throttling(self._clock())

    @property
    def agent_in_flight(self) -> int:
        """Agent turns holding a slot or a borrowed one, less those asleep before a
        retry or parked in a tool call: what the learned caps count."""
        return self._flying(ANYONE)

    def _flying(self, who: ThrottleKey) -> int:
        """:attr:`agent_in_flight` of the turns under *who*'s limit."""
        self._sweep_parked()
        return self.capacity.in_flight(who)

    @property
    def parked(self) -> int:
        """Agent turns parked in a tool call (:meth:`note_in_tool`)."""
        self._sweep_parked()
        return self._parked

    def _tightest(self) -> "LearnedCap | None":
        """The learned cap status reads show: the lowest one any account has."""
        states = list(self.capacity.states.values())  # read from any thread
        learned = [s.learned for s in states if s.learned is not None]
        capped = [(c.cap, i) for i, c in enumerate(learned) if c.cap is not None]
        return learned[min(capped)[1]] if capped else (learned[-1] if learned else None)

    @property
    def learned_cap(self) -> int | None:
        """The lowest learned cap on agent turns, or ``None`` while none is learned."""
        learned = self._tightest()
        return learned.cap if learned is not None else None

    def learned_cap_state(self) -> dict[str, Any]:
        """The learned cap for status reads: counts only. It changes nothing, since a
        status read may run on any thread and only the gateway's loop may park a turn:
        a turn due to park is counted as parked here and parked at the loop's next read."""
        cut = self._clock() - PARK_SECS
        due = [
            held
            for key, since in list(self._in_tool.items())
            if since <= cut and (held := self._held.get(key)) is not None and held.agent
        ]
        state: dict[str, Any] = {
            "cap": None,
            "agent_in_flight": self.capacity.in_flight(ANYONE) - sum(h.counts for h in due),
            "parked": self._parked + sum(not h.parked for h in due),
            "park_unknown_keys": self._park_unknown,
        }
        learned = self._tightest()
        if learned is not None:
            state.update(learned.state(self._clock()))
        return state

    def _all_resumers(self) -> "list[tuple[str, asyncio.Future[None]]]":
        return [entry for state in self.capacity.states.values() for entry in state.resumers]

    # -- writes --

    def bind_throttle(self, key: str, who: ThrottleKey) -> None:
        """*key*'s held turn runs under *who*'s limit: known once its session exists. The
        line is read again, since the limit it was counted under has room for one more."""
        if self._rebind(key, who):
            self._wake()

    def _rebind(self, key: str, who: ThrottleKey) -> bool:
        """:meth:`bind_throttle` without the wake; whether the turn's limit changed."""
        held = self._held.get(canonical_key(key)) if key else None
        if held is None:
            return False
        who = who.filled(held.throttle)
        if who == held.throttle:
            return False
        self._count(held, -1)
        held.throttle = who
        self._count(held, +1)
        if held.counts:
            self._note_width(who)
        return True

    def _count(self, held: "_Held", by: int) -> None:
        """Move *held* in (+1) or out (-1) of its key's counts, when the cap counts it."""
        if held.counts:
            state = self.capacity.throttle(held.throttle)
            state.agents += by
            state.held_kind_agents += by * held.held_kind

    def note_throttle(
        self,
        *,
        key: str = "",
        per_account: bool = False,
        retry_after: float | None = None,
        account: str = "",
    ) -> None:
        """The model account throttled a turn (*key*'s, when known).

        A *per_account* rate throttle, while the learned cap is on, lowers its account's
        cap and holds nothing: that account's agent work past the cap waits for running
        turns to end. Any other throttle holds new agent turns for *retry_after* seconds
        when the server sent one (at most :data:`RETRY_AFTER_HOLD_MAX_SECS`), else for
        :data:`THROTTLE_HOLD_SECS`. While held, only a person's turn, a conductor's,
        or a child its parent lends a slot to starts; the line then moves on its own.
        *account* names the sign-in the throttled turn ran under. On a hold, name it only
        when the limit is that account's own: without it the hold is the service's, for
        every account on the turn's harness, so another sign-in does not pass it.
        """
        if not self.enabled:
            return
        now = self._clock()
        self.capacity.prune(now)
        key = canonical_key(key) if key else ""
        if account:
            self._rebind(key, ThrottleKey(account))  # no wake before the throttle is noted
        held = self._held.get(key) if key else None
        known = held.throttle if held is not None else ANYONE
        if per_account and self._cap_on():
            state = self.capacity.throttle(ThrottleKey(account).filled(known))
            self._note_width_throttled(state, now)
            learned = self._learn(state)
            if key and key in self._person_keys:
                state.pause_until = now + PERSON_PAUSE_SECS
                state.paused_for, state.pause_granted = key, False
                learned.note_person_throttle(
                    agents=self._flying(state.key), account=account, now=now
                )
                return
            own = held is not None and held.counts
            learned.note_throttle(
                others=self._flying(state.key) - int(own), own=own, account=account, now=now
            )
            return
        state = self.capacity.throttle(ThrottleKey(account, known.backend))
        self._note_width_throttled(state, now)
        hold = THROTTLE_HOLD_SECS
        if retry_after is not None:
            hold = min(max(0.0, float(retry_after)), RETRY_AFTER_HOLD_MAX_SECS)
        if now + hold <= state.held_until:
            return  # an earlier, longer hold already covers it
        state.held_until = now + hold
        self._arm_hold()

    def _arm_hold(self) -> None:
        """Wake the line when the next hold ends."""
        now = self._clock()
        ends = [s.held_until for s in self.capacity.states.values() if s.held_until > now]
        if self._hold_handle is not None:
            self._hold_handle.cancel()
            self._hold_handle = None
        if not ends:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._hold_handle = loop.call_later(min(ends) - now, self._hold_over)

    def _hold_over(self) -> None:
        self._hold_handle = None
        self._arm_hold()
        self._wake()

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

    @staticmethod
    def _learn(state: ThrottleState) -> "LearnedCap":
        if state.learned is None:
            from kiro_crew.learned_throttle_cap import LearnedCap

            state.learned = LearnedCap()
        return state.learned

    def _capping(self, who: ThrottleKey) -> "list[tuple[ThrottleState, LearnedCap, int]]":
        """Each learned cap *who* runs under: its state, the cap and its number."""
        return [
            (state, state.learned, state.learned.cap)
            for state in self.capacity.meeting(who)
            if state.learned is not None and state.learned.cap is not None
        ]

    def _capped(self, priority: int, who: ThrottleKey = ANYONE) -> bool:
        """Whether a learned cap keeps agent work of *priority* under *who* waiting now."""
        if not _is_agent(priority):
            return False
        capping = self._capping(who)
        if not capping or not self._cap_on():
            return False
        capped = False
        for state, learned, cap in capping:
            # A person's turn opens a stream on the same account: agent work runs one
            # place below the cap, so a person always finds one free.
            waiting = any(s.resumers for s in self.capacity.meeting(state.key))
            if self._flying(state.key) >= max(1, cap - 1) or waiting:
                learned.note_pressed(self._clock())
                capped = True
        return capped

    @staticmethod
    def _width_of(state: ThrottleState) -> "StartWidth":
        if state.start_width is None:
            from kiro_crew.learned_throttle_cap import StartWidth

            state.start_width = StartWidth()
        return state.start_width

    def _note_width(self, who: ThrottleKey) -> None:
        """Agent turns under *who* moved: every width that counts them sees the new count."""
        self.capacity.throttle(who)
        now = self._clock()
        for state in self.capacity.meeting(who):
            self._width_of(state).note(self._flying(state.key), now)

    def _note_width_throttled(self, state: ThrottleState, now: float) -> None:
        for met in self.capacity.meeting(state.key):
            self._width_of(met).note_throttle(now)

    def _agents_full(self, who: ThrottleKey = ANYONE) -> bool:
        """Whether one more agent turn under *who* would pass a learned cap now, or with
        none learned the start width."""
        if not self._cap_on():
            return False
        capping = self._capping(who)
        if not capping:
            width = self._width_of(self.capacity.throttle(who)).width(
                self._flying(who), self._clock()
            )
            kinds = sum(state.held_kind_agents for state in self.capacity.meeting(who))
            return width is not None and kinds >= width
        full = False
        for state, learned, cap in capping:
            if self._flying(state.key) >= max(1, cap - 1):
                learned.note_pressed(self._clock(), admitted=True)
                full = True
        return full

    def _held_back(self, priority: int, key: str = "", who: ThrottleKey = ANYONE) -> bool:
        # A top-up's placeholder (weigh_whole) is no model turn: the learned cap skips it.
        return priority > PRIORITY_CONDUCTOR and (
            self.throttle_held(who)
            or (not key.endswith(_WHOLE_ROOM) and self._capped(priority, who))
        )

    @contextlib.asynccontextmanager
    async def off_cap(self, key: str) -> AsyncIterator[None]:
        """Around an agent turn's sleep before its own retry: no model call is in
        flight, so it stops counting against the learned cap, keeping its slot and
        its session; when the sleep ends it passes the cap again, ahead of new work.
        With no learned cap over it, it changes nothing."""
        key = canonical_key(key) if key else ""
        held = self._held.get(key) if key else None
        if held is None or not held.agent or held.retrying or not self._capping(held.throttle):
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
        if held.parked or not self._agents_full(held.throttle):
            self._count_again(key)
            return
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        self.capacity.throttle(held.throttle).resumers.append((key, future))
        self._arm_recheck(loop)
        try:
            with cron_wake_fabric.waiting(key):
                await future
        except BaseException:
            self._drop_resumer(key, future)
            self._count_again(key)
            raise

    def _drop_resumer(self, key: str, future: "asyncio.Future[None]") -> bool:
        """Take one waiting return out of the line; whether it was in it."""
        for state in self.capacity.states.values():
            if (key, future) in state.resumers:
                state.resumers.remove((key, future))
                self._disarm_recheck_if_idle()
                return True
        return False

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
        state = self.capacity.throttle(held.throttle)
        resumers = state.resumers
        if not any(waiting in self._returns for _key, waiting in resumers):
            state.line_moved_at = self._clock()  # the first return hold starts the count
        resumers.append((key, future))
        if key in self._person_children:
            # A person's own sub-agent's return goes first among held returns, behind
            # the ones of the same kind held before it: the held returns of other
            # turns each move one return place back, and every other entry (an
            # off_cap waiter) keeps its place, so nothing else waits longer.
            places = [i for i, (k, f) in enumerate(resumers) if f in self._returns]
            places = [i for i in places if resumers[i][0] not in self._person_children]
            moved = [resumers[-1]] + [resumers[i] for i in places]
            for at, entry in zip(places + [len(resumers) - 1], moved):
                resumers[at] = entry
        self._returns.add(future)
        self._wake()  # behind any turn already waiting, never ahead of it
        if future.done():
            return None
        self._arm_recheck(loop)
        return future

    async def await_return(self, key: str, future: "asyncio.Future[None]") -> None:
        """Wait out :meth:`takes_return`'s *future*. Each wait lasts until the line
        would count as stuck (:data:`RETURN_HOLD_MAX_SECS` with nobody let go), and
        then :meth:`_wake_resumers` lets the front return hold go: one per bound, never
        more. A cancel (Stop, close, shutdown) lets the turn count again."""
        try:
            while not future.done():
                moved_at = max(
                    (s.line_moved_at for s in self._waiting_on(future)), default=self._clock()
                )
                left = moved_at + RETURN_HOLD_MAX_SECS - self._clock()
                with contextlib.suppress(asyncio.TimeoutError), cron_wake_fabric.waiting(key):
                    await asyncio.wait_for(asyncio.shield(future), max(left, 0.0))
                self._wake()
        finally:
            self.drop_return(key, future)

    def _waiting_on(self, future: "asyncio.Future[None]") -> list[ThrottleState]:
        states = self.capacity.states.values()
        return [s for s in states if any(waiting is future for _key, waiting in s.resumers)]

    def drop_return(self, key: str, future: "asyncio.Future[None]") -> None:
        """End :meth:`takes_return`'s hold on *key* now, if it still waits."""
        key = canonical_key(key) if key else ""
        if self._drop_resumer(key, future):
            self._count_again(key)

    def _count_again(self, key: str) -> None:
        """*key*'s retry sleep is over: it counts again unless it is parked."""
        held = self._held.get(key)
        if held is not None:
            self._recount(held, retrying=False)
            self._note_width(held.throttle)

    def _recount(
        self, held: "_Held", *, retrying: bool | None = None, parked: bool | None = None
    ) -> None:
        """Set *held*'s retry and park state and move the counts to match: the one
        place a held turn's state changes how many the learned cap counts."""
        was_parked = held.parked
        self._count(held, -1)
        if retrying is not None:
            held.retrying = retrying
        if parked is not None:
            held.parked = parked
        self._count(held, +1)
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
                self._note_width(held.throttle)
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

    def _throttle_granted(self, key: str, held: "_Held") -> None:
        """*key* was granted *held*: it counts, and a person's retry may have begun."""
        self._count(held, +1)
        if held.counts:
            self._note_width(held.throttle)
        for state in self.capacity.states.values():
            state.pause_granted = state.pause_granted or key == state.paused_for

    def _throttle_ended(self, key: str, held: "_Held") -> None:
        """*key*'s *held* turn ended: it counts no more, and nothing is left to hold."""
        self._in_tool.pop(key, None)
        self._parked -= int(held.parked)
        self._count(held, -1)
        if held.counts:
            for state in self.capacity.meeting(held.throttle):
                if state.learned is not None:
                    state.learned.note_ended(self._clock())
        for state in self.capacity.states.values():
            if key == state.paused_for and state.pause_granted:
                state.pause_until = 0.0  # that person's retry ran: releases go on
            for item in [r for r in state.resumers if r[0] == key]:
                state.resumers.remove(item)
                if not item[1].done():
                    item[1].set_result(None)

    def _lift_caps(self) -> None:
        """Drop each cap a quiet, idle stretch ended; a lifted cap holds no turn back from
        its retry."""
        lifted = False
        for state in self.capacity.states.values():
            if state.learned is not None:
                lifted = state.learned.maybe_lift(self._clock()) or lifted
        if lifted and self._all_resumers():
            self._wake()

    def _age_caps(self) -> None:
        """Time alone can earn a cap's next step, or lift it, while its line waits."""
        for state in self.capacity.states.values():
            if state.learned is not None:
                state.learned.maybe_increase(self._clock())
                state.learned.maybe_lift(self._clock())

    def _holder(self) -> str:
        """What holds the line back now, read without noting a press on a cap."""
        for state, _learned, cap in self._capping(ANYONE):
            flying = self._flying(state.key)
            if self._cap_on() and flying >= max(1, cap - 1):
                return f"learned cap {cap} with {flying} in flight"
        return "a throttle hold" if self.throttle_held() else "the width"

    def _wake_resumers(self) -> None:
        """Let go every return there is room for, each account's line on its own."""
        for state in list(self.capacity.states.values()):
            resumers, index = state.resumers, 0
            # The line let nobody go for a bound: its front return hold goes, once, even
            # in a person's pause.
            stuck = self._clock() - state.line_moved_at >= RETURN_HOLD_MAX_SECS
            while index < len(resumers):
                key, future = resumers[index]
                is_return = future in self._returns
                if is_return and not stuck and self._paused(state):
                    index += 1  # a person's retry first; off_cap's waiters do not wait on it
                    continue
                if self._agents_full(state.key) and not (stuck and is_return):
                    if not stuck:
                        break
                    index += 1  # a stuck line walks past off_cap waiters to its front hold
                    continue
                stuck = False
                state.line_moved_at = self._clock()
                del resumers[index]
                self._count_again(key)  # also when a cancel or the bound ended it first
                if not future.done():
                    future.set_result(None)

    def _paused(self, state: ThrottleState) -> bool:
        """Whether a person's throttle on *state*'s account pauses its returns now."""
        now = self._clock()
        return any(now < met.pause_until for met in self.capacity.meeting(state.key))
