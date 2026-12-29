"""The runtime lease table: which session holds which runtime process.

:class:`RuntimeOwnership` (one instance, :data:`RUNTIME_OWNERSHIP`) leases a chat or
worker session onto a runtime process. This is main's table, byte-equal to its
lines in :mod:`kiro_crew.runtime_ownership` before the split. The runtime fabric's
table (start placement, spread, reap of a dead runtime, warm spares) is a subclass
in :mod:`kiro_crew.runtime_ownership_leases_fabric`, built only with the switch on;
callers reach the table in use through :func:`kiro_crew.runtime_ownership.table`.
The tenancy half and the module-level API stay in :mod:`kiro_crew.runtime_ownership`;
this module never imports it, and logs under its name.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

logger = logging.getLogger("kiro_crew.runtime_ownership")

#: Leases one chat runtime may serve. ONE, so every chat session keeps its own
#: process: at this cap no acquisition can join an occupied runtime, so each
#: release is a last release and hands the process straight back. Raising it is a
#: behaviour change and needs the eligibility rules that decide WHICH sessions
#: may share a process, which do not live here.
CHAT_RUNTIME_CAP = 1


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

    def __init__(self) -> None:
        self._entries: list[_Entry] = []
        self._by_lease: dict[str, _Entry] = {}
        self._last_for_session: dict[str, _Entry] = {}
        self._foundings: list[_Founding] = []

    # -- writes --

    async def acquire(
        self,
        key: Hashable,
        session_key: str,
        spawn: Callable[[], Awaitable[OwnedRuntime]],
        *,
        cap: int = CHAT_RUNTIME_CAP,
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
        while True:
            self._drop_dead()
            entry = self._pick(key, cap=cap, session_key=session_key)
            if entry is not None:
                return self._mint(entry, session_key, cap=cap, joined=True)
            founding = next(
                (
                    f
                    for f in self._foundings
                    if f.key == key and len(f.sessions) < cap
                    # Same rule as _Entry.admits, one step earlier: this session
                    # could not join the runtime being launched, so it founds its
                    # own now instead of waiting out a launch it must then leave.
                    and session_key not in f.sessions
                ),
                None,
            )
            if founding is None:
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
                return self._mint(published, session_key, cap=cap, joined=True)
        founding = _Founding(
            key=key, done=asyncio.get_running_loop().create_future(), sessions=[session_key]
        )
        self._foundings.append(founding)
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
            entry = _Entry(runtime=runtime, key=key, closed=closed)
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
            if not founding.done.done():
                founding.done.set_result(None)

    def _mint(self, entry: _Entry, session_key: str, *, cap: int, joined: bool) -> Acquisition:
        lease = uuid.uuid4().hex
        entry.leases[lease] = session_key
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

    async def release(self, lease: str) -> OwnedRuntime | None:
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
        """
        entry = self._by_lease.pop(lease, None)
        if entry is None:
            return None
        entry.leases.pop(lease, None)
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
        self._forget_entry(entry)
        logger.info(
            "runtime_ownership outcome=last_release pid=%s",
            _pid_of(entry.runtime),
        )
        return entry.runtime

    # -- reads --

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

    def close_runtimes_to_joins(self, match: Callable[[object], bool]) -> int:
        """:meth:`close_to_joins` for each live runtime OBJECT *match* accepts; how many closed.

        By object, not pid, for the reason :meth:`leases_on_runtime` gives.
        """
        closed = 0
        for entry in self._entries:
            if entry.closed or not match(entry.runtime) or not self._alive(entry):
                continue
            entry.closed = True
            closed += 1
            logger.info("runtime_ownership outcome=closed_to_joins pid=%s", _pid_of(entry.runtime))
        return closed

    def shared_with_others(self, session_key: str) -> OwnedRuntime | None:
        """The live runtime *session_key* landed on last, while another session holds it."""
        entry = self._last_for_session.get(session_key)
        if entry is None or entry.key is entry.runtime or not self._alive(entry):
            return None
        others = any(held != session_key for held in entry.leases.values())
        return entry.runtime if others else None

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

    # -- internals --

    def _pick(self, key: Hashable, *, cap: int, session_key: str) -> _Entry | None:
        sticky = self._last_for_session.get(session_key)
        if (
            sticky is not None
            and any(e is sticky for e in self._entries)
            and sticky.key == key
            and sticky.admits(session_key, cap=cap)
            and self._alive(sticky)
        ):
            return sticky
        for entry in self._entries:
            if entry.key == key and entry.admits(session_key, cap=cap) and self._alive(entry):
                return entry
        return None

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
                if orphaned:
                    logger.warning(
                        "runtime_ownership outcome=dead_runtime_dropped pid=%s sessions=%d",
                        _pid_of(entry.runtime),
                        len(orphaned),
                    )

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
