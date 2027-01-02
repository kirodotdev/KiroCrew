"""Loops another store keeps, seen and changed through :class:`AutoNudgeService`.

Every reader of loop state asks the service (``get_by_id``, ``get_by_slot``, ``list_all``),
and every writer calls one of its methods. A **bridge** is a store of loops the service
answers for beside its own: its loops read as :class:`NudgeLoop` views, built fresh on each
read and never stored, and a write whose id or chat is a bridge's goes to that bridge. The
service's own loops are asked first, so a loop of its own takes every path it took before.

The service holds its bridges in ``AutoNudgeService._bridges``. Each routed writer
(``mutations.update``, ``remove``, ``remove_by_slot``, ``firing.fire_now``,
``timers.release_approval_hold`` and the ``notify_*`` producers) asks :func:`by_id` or
:func:`by_slot` first and runs its own body unchanged when the answer is None.

:class:`ScheduleBridge` is the bridge of the plain nudge loops on the quiet-time schedule
(``scheduling.loops``). With :data:`SWITCH` on, a plain dashboard arm goes there while the
schedule runs (:func:`route`), and the service's running plain dashboard loops are carried
there at start (:meth:`ScheduleBridge.carry`): each keeps its id, and its old row stays,
stopped :data:`MOVED_REASON`, for an older build to show as paused; no reader here sees it.
With it off, neither happens; a loop job already there runs, shows and edits as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import logging
from collections.abc import Awaitable, Callable, Iterator
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from kiro_crew.autonudge_service.model import (
    CONSECUTIVE_FAILURE_REASON,
    CYCLE_CAP_REASON,
    MANUAL_STOP_REASON,
    RUNTIME_BUDGET_REASON,
    SERVICE_SHUTTING_DOWN_MESSAGE,
    SESSION_START_FAILURE_REASON,
    AutoNudgeStaleBaseline,
    NudgeAdmissionReason,
    NudgeAdmissionRefused,
    NudgeLoop,
    _MutationAdmission,
)

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.cron_service.model import CronJob
    from kiro_crew.scheduling.chat_wakes import ChatWakes

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")

T = TypeVar("T")

#: The stop reason of an old row whose loop runs on the quiet-time schedule now. An older
#: build shows it as a paused loop; this build reads around it.
MOVED_REASON = "moved_to_schedule"
#: The switch that sends new plain loops to the schedule, read as the gateway started.
SWITCH = "channel_servers.loops_on_schedule"
#: Who arms the loop being added, set by the one chokepoint (``autonudge_authz``) and, for a
#: workflow, the right of the turn that started its run: ``{"source", "follows"}``.
_ARMING: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "autonudge_arming", default=None
)
#: Each arm source, as a loop job's ``origin``.
_ORIGINS = MappingProxyType(
    {"dashboard": "popover", "mcp-directive": "monitor_start", "workflow": "workflow"}
)


@contextlib.contextmanager
def arming(**fields: Any) -> Iterator[None]:
    """Name the arm the service adds inside this block (``source``, ``follows``)."""
    token = _ARMING.set({**(_ARMING.get() or {}), **fields})
    try:
        yield
    finally:
        _ARMING.reset(token)


def switched_on() -> bool:
    """Whether this gateway started with :data:`SWITCH` on (off outside a gateway)."""
    from kiro_crew.dashboard.dev_switches_at_start import started_on

    return started_on(SWITCH)


def moved(loop: NudgeLoop | None) -> bool:
    """Whether *loop*, a row of the service's own, was carried to the quiet-time schedule."""
    return loop is not None and not loop.active and loop.stopped_reason == MOVED_REASON


def shown(svc: AutoNudgeService, loop: NudgeLoop | None) -> bool:
    """Whether *loop*, a row of the service's own, is one its readers show: not carried to
    the quiet-time schedule, and not replaced by a loop job (:func:`replaced_own`)."""
    return (
        loop is not None
        and not moved(loop)
        and not replaced_own(svc, loop.id)
        and not carried_own(svc, loop.id)
    )


def occupant(
    svc: AutoNudgeService, slot_key: str, *, replace_existing: bool, replace_stopped: bool
) -> tuple[NudgeLoop | None, NudgeLoop | None, NudgeLoop | None]:
    """An old-engine arm's view of *slot_key*, one loop per chat across both stores:
    ``(own, hidden, job)``. A row of *svc*'s own its readers hide (carried, replaced) holds
    no slot and goes in the arm's save (*hidden*); a loop job holds it (*job*), refused or
    replaced as the old engine's ``add`` would. Raises ``MonitorUpdateConflict``."""
    from kiro_crew.autonudge_service.model import SLOT_TAKEN, MonitorUpdateConflict
    from kiro_crew.autonudge_service.mutations import _refuse_retained_stop

    own = svc._find_by_slot(slot_key)
    if shown(svc, own):
        return own, None, None
    job = view_by_slot(svc, slot_key) or arm_holder(svc, slot_key)
    if job is not None and not replace_existing and (job.active or not replace_stopped):
        raise MonitorUpdateConflict(SLOT_TAKEN)
    if job is not None and not replace_existing:
        _refuse_retained_stop(job, default_patrol=False)
    return None, own, job


async def vacate(svc: AutoNudgeService, hidden: NudgeLoop | None, job: NudgeLoop | None) -> None:
    """Once an arm that :func:`occupant` let through is stored: its *hidden* row leaves the
    service's memory and trust record, and the loop *job* it replaced goes (or wakes nothing
    until it does). The caller holds the service's lock."""
    if hidden is not None:
        svc.remove_sync(hidden.id, persist=False, emit=False)
        svc._revoke_self_arm_for(hidden)
    bridge = by_id(svc, job.id) if job is not None else None
    if job is not None and bridge is not None:
        await bridge.retire(job.id)


def hidden_own(svc: AutoNudgeService) -> list[str]:
    """The ids of *svc*'s own rows its readers do not show (:func:`shown`)."""
    return [loop.id for loop in list(svc._loops.values()) if not shown(svc, loop)]


def replaced_own(svc: AutoNudgeService, loop_id: str) -> bool:
    """Whether a loop job replaced *svc*'s own loop *loop_id* and its removal has not
    landed: the job's arm named it (``LoopRow.replaces``), or the settle at start found
    the job newer. It wakes nothing (``firing._run_timer_callback``) and no reader shows
    it; each of its fires tries the removal again."""
    return any(
        isinstance(bridge, ScheduleBridge) and bridge.replaces(loop_id)
        for bridge in getattr(svc, "_bridges", ())
    )


async def retire_own(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    """Remove *svc*'s own *loop*, which a loop job replaced, with a ``replaced`` stop
    record; its timer, armed again first, tries it again when this fails."""
    svc._arm_timer(loop, delay=float(loop.idle_secs))

    async def remove() -> None:
        try:
            with own_store():
                await svc.remove(loop.id, stop_reason="replaced")
        except Exception:  # noqa: BLE001 - it stays replaced; its next fire tries again
            logger.warning("AutoNudge: replaced loop %s stays until its removal lands", loop.id)

    task = asyncio.ensure_future(remove())
    svc._inflight_adds.add(task)
    task.add_done_callback(svc._inflight_adds.discard)


async def retired_first(svc: AutoNudgeService, loop_id: str) -> None:
    """Before *svc*'s own loop *loop_id* goes by a person's removal: a loop job of its chat
    it replaced whose mark is in memory only (``Loops.retire`` could not write it) goes
    first, so it never comes back as the chat's loop, also after a restart. Raises
    ``OSError`` while it stays."""
    own = svc._loops.get(loop_id)
    if own is None:
        return
    for bridge in svc._bridges:
        wakes = bridge._find() if isinstance(bridge, ScheduleBridge) else None
        if wakes is None:
            continue
        for job in wakes.loops.jobs_of(None):
            if _view(wakes, job).slot_key != own.slot_key or not wakes.loops.retiring(job.id):
                continue
            if not await wakes.loops.retire(job.id) and not wakes.loops.marked(job.id):
                raise OSError("the loop this one replaced is not removed yet. Try again.")


def own_by_id(svc: AutoNudgeService, loop_id: str) -> NudgeLoop | None:
    """*svc*'s own loop *loop_id*, unless it was carried away or replaced."""
    loop = svc._loops.get(loop_id)
    return loop if shown(svc, loop) else None


def own_by_slot(svc: AutoNudgeService, slot_key: str) -> NudgeLoop | None:
    """*svc*'s own loop on *slot_key*, unless it was carried away or replaced."""
    loop = svc._find_by_slot(slot_key)
    return loop if shown(svc, loop) else None


#: The stops the old engine announces as ``expired`` (``firing._timer``), which tells the
#: owner the loop ran out.
_EXPIRED_REASONS = frozenset(
    {
        CYCLE_CAP_REASON,
        RUNTIME_BUDGET_REASON,
        SESSION_START_FAILURE_REASON,
        CONSECUTIVE_FAILURE_REASON,
    }
)


class Bridge(Protocol):
    """A store of loops the service answers for. Ids and chats are its own: the service
    asks it only for an id or a chat none of its own loops has."""

    def by_id(self, loop_id: str) -> NudgeLoop | None: ...

    def by_slot(self, slot_key: str) -> NudgeLoop | None: ...

    def views(self) -> list[NudgeLoop]: ...

    async def update(self, loop_id: str, patch: dict[str, Any]) -> NudgeLoop | None: ...

    async def remove(self, loop_id: str, reason: str, detail: str = "") -> NudgeLoop | None: ...

    async def retire(self, loop_id: str) -> bool: ...

    async def fire_now(self, loop_id: str) -> tuple[NudgeLoop | None, str, int]: ...

    async def release(self, slot_key: str, *, arm: bool) -> bool: ...

    def hold(self, slot_key: str) -> None: ...

    def start_failed(self, slot_key: str) -> None: ...

    async def failed(self, loop_id: str, *, spent_limit: bool = False) -> None: ...

    def landed(self, slot_key: str) -> None: ...


#: Set while the bridge writes a row of the service's own store whose id a loop job
#: carried from it shares: the write is that row's, never the job's (:func:`own_store`).
_OWN_STORE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "autonudge_own_store", default=False
)


@contextlib.contextmanager
def own_store() -> Iterator[None]:
    """Inside this block, a write by loop id goes to the service's own store."""
    token = _OWN_STORE.set(True)
    try:
        yield
    finally:
        _OWN_STORE.reset(token)


def by_id(svc: AutoNudgeService, loop_id: str) -> Bridge | None:
    """The bridge whose loop *loop_id* is; None for one of *svc*'s own, or none."""
    if not svc._bridges or _OWN_STORE.get() or own_by_id(svc, loop_id) is not None:
        return None
    return next((bridge for bridge in svc._bridges if bridge.by_id(loop_id) is not None), None)


def arm_holder(svc: AutoNudgeService, slot_key: str) -> NudgeLoop | None:
    """A running watch on MCP events armed under ``channel_servers.watches_on_events`` in
    *slot_key*'s chat: it holds no place for the service's readers (:func:`holds_slot`),
    but an old-engine arm there is refused or replaces it, one automation per chat, as it
    is for a loop job. None for any other chat, and always with the switch off."""
    from kiro_crew.autonudge_service import event_bridge

    return event_bridge.switch_watch(svc, slot_key)


def holds_slot(bridge: Bridge) -> bool:
    """Whether *bridge*'s loop takes its chat's one place, so an old-engine arm there is
    refused or replaces it. A bridge says no with ``holds_slot = False``
    (``event_bridge.EventBridge``: a watch on MCP events sits beside any loop)."""
    return bool(getattr(bridge, "holds_slot", True))


def by_slot(svc: AutoNudgeService, slot_key: str) -> Bridge | None:
    """The bridge whose loop holds *slot_key*'s place; None when *svc* has one there. A
    bridge whose loop holds no place (:func:`holds_slot`) is never the answer, so a
    slot's writers and producers never reach it."""
    if not svc._bridges or own_by_slot(svc, slot_key) is not None:
        return None
    holding = (b for b in svc._bridges if holds_slot(b))
    return next((bridge for bridge in holding if bridge.by_slot(slot_key) is not None), None)


def view_by_slot(svc: AutoNudgeService, slot_key: str) -> NudgeLoop | None:
    """The bridge loop that holds *slot_key*'s place, for an entry point that would
    otherwise read *svc*'s own store alone; None when *svc* has one there."""
    bridge = by_slot(svc, slot_key)
    return bridge.by_slot(slot_key) if bridge is not None else None


def admitted(svc: AutoNudgeService, admission: _MutationAdmission | None = None) -> bool:
    """Whether a write may still start: the guard every service writer passes, so a bridge
    loop is not changed after shutdown closed admission either."""
    return svc._mutation_allowed(admission)


async def drained(svc: AutoNudgeService, work: Awaitable[T]) -> T:
    """Run a bridge loop's admitted *work* as one of *svc*'s public mutations: registered
    where ``shutdown`` drains them, and done to its end when the caller is cancelled."""
    task = asyncio.ensure_future(work)
    svc._inflight_adds.add(task)
    task.add_done_callback(svc._inflight_adds.discard)
    return await asyncio.shield(task)


def admit(svc: AutoNudgeService, admission: _MutationAdmission | None = None) -> None:
    """:func:`admitted`, raised as the service's own writers raise it."""
    if not admitted(svc, admission):
        raise NudgeAdmissionRefused(
            SERVICE_SHUTTING_DOWN_MESSAGE, reason=NudgeAdmissionReason.SERVICE_SHUTTING_DOWN
        )


async def update(
    bridge: Bridge,
    loop_id: str,
    patch: dict[str, Any],
    *,
    expected_generation: int | None,
    expect_fingerprint: str | None,
    precondition: Callable[[NudgeLoop], bool] | None,
    on_absent: Callable[[], None] | None,
) -> NudgeLoop | None:
    """``mutations.update`` for a bridge's loop: the same precondition, generation fence
    and fingerprint fence, then *patch* (the update's other arguments, None ones left out)."""
    view = bridge.by_id(loop_id)
    if view is None:
        if on_absent is not None:
            on_absent()
        return None
    if precondition is not None and not precondition(view):
        return None
    if expected_generation is not None and view.config_generation != expected_generation:
        return view
    if expect_fingerprint is not None and (
        not expect_fingerprint or view.goal_token != expect_fingerprint
    ):
        raise AutoNudgeStaleBaseline(loop_id)
    takes_judge = bool(getattr(bridge, "takes_judge", False))
    if (patch.get("judge") is not None and not takes_judge) or str(
        patch.get("watch") or ""
    ).strip():
        raise ValueError("this loop takes no judge and no watch")
    # Taken again under the loop's own edit lock, so two editors of one read cannot both
    # write.
    return await bridge.update(loop_id, {**patch, "expect_fingerprint": expect_fingerprint})


async def remove(
    bridge: Bridge,
    loop_id: str,
    reason: str,
    detail: str = "",
    *,
    precondition: Callable[[NudgeLoop], bool] | None,
    on_absent: Callable[[], None] | None,
) -> bool:
    """``mutations.remove`` for a bridge's loop."""
    view = bridge.by_id(loop_id)
    if view is None:
        if on_absent is not None:
            on_absent()
        return False
    if precondition is not None and not precondition(view):
        return False
    return await bridge.remove(loop_id, reason, detail) is not None


# ── The quiet-time schedule's loops ──


def join_loop_jobs(
    svc: AutoNudgeService, find: Callable[[], ChatWakes | None], *, started: bool = False
) -> None:
    """Have *svc* answer for the loop jobs of the gateway's schedule, which *find* returns
    (None until it starts), and hear their changes once it runs. Called when the service
    is built or *started* (its store loaded) and when the schedule starts, in any order.
    Once both run, a chat that holds a loop in each is settled, then the service's running
    plain dashboard loops are carried there, once (:meth:`ScheduleBridge.start`)."""
    bridge = next((b for b in svc._bridges if isinstance(b, ScheduleBridge)), None)
    if bridge is None:
        bridge = ScheduleBridge(svc, find)
        svc._bridges.append(bridge)
    bridge.loaded = bridge.loaded or started
    wakes = find()
    if wakes is not None:
        bridge.attach(wakes)
        if bridge.loaded and not bridge.settling:
            bridge.settling = True
            try:
                task = asyncio.ensure_future(bridge.start())
            except RuntimeError:
                return
            svc._inflight_adds.add(task)
            task.add_done_callback(svc._inflight_adds.discard)


def bridged_loops(svc: AutoNudgeService) -> list[NudgeLoop]:
    """The loops *svc* reads from its bridges, not from its own store."""
    return [view for bridge in svc._bridges for view in bridge.views()]


def schedule_of(svc: AutoNudgeService) -> ScheduleBridge | None:
    """*svc*'s bridge to the quiet-time schedule while that schedule runs, else None."""
    for bridge in svc._bridges:
        if isinstance(bridge, ScheduleBridge) and bridge._find() is not None:
            return bridge
    return None


def plain(loop: NudgeLoop) -> bool:
    """Whether *loop* is a plain dashboard loop: no watch, no judge, no gate, no patrol."""
    from kiro_crew.autonudge_service.model import is_channel_key

    return not (
        loop.gate
        or loop.monitor is not None
        or loop.judge
        or loop.default_patrol
        or is_channel_key(loop.slot_key)
    )


async def route(
    svc: AutoNudgeService,
    slot_key: str,
    message: str,
    *,
    idle_secs: int,
    max_cycles: int,
    stop_sentinel_path: str,
    max_runtime_secs: int,
    banner: str,
    gate: bool,
    judge: dict | None,
    watch: str,
    replace_existing: bool,
    replace_stopped: bool,
    self_armed: bool,
    loop_id: str | None,
    default_patrol: bool,
    plain_surface: bool,
    retire_stale_stop_sentinel: Any,
    admission: _MutationAdmission | None,
) -> NudgeLoop | None:
    """The loop ``AutoNudgeService.add`` arms on the quiet-time schedule, or None when the
    arm stays on the old engine: a gated, judged, watched or patrol arm, a channel's, one
    with no saved transcript, one the old engine holds the slot with a watch for, or any
    arm while the schedule or :data:`SWITCH` is off. One loop per chat across both: an existing one is
    refused or replaced as the old engine's ``add`` would, and removed only once the new
    job is stored. The caller holds the maintenance lock."""
    from kiro_crew.autonudge_service.model import SLOT_TAKEN, MonitorUpdateConflict, is_channel_key
    from kiro_crew.autonudge_service.mutations import _refuse_retained_stop
    from kiro_crew.scheduling.loops import MAX_CYCLES_LIMIT

    if not switched_on():
        return None  # Off: every new arm is the old engine's, with its rights.
    arm = _ARMING.get() or {}
    source = arm.get("source")
    if gate or watch or judge or default_patrol or not plain_surface or source not in _ORIGINS:
        return None
    if is_channel_key(slot_key) or not 0 <= int(max_cycles) <= MAX_CYCLES_LIMIT:
        return None
    bridge = schedule_of(svc)
    found = bridge.chat_of_slot(slot_key) if bridge is not None else None
    if bridge is None or found is None:
        return None
    slot, chat = found
    own, held = own_by_slot(svc, slot_key), bridge.by_slot(slot_key)
    if own is not None and not plain(own):
        return None  # The old engine's arm keeps its own guards for a watch it replaces.
    for existing in (own, held):
        if existing is None:
            continue
        if not replace_existing and (existing.active or not replace_stopped):
            raise MonitorUpdateConflict(SLOT_TAKEN)
        if not replace_existing:
            _refuse_retained_stop(existing, default_patrol=False)
    if retire_stale_stop_sentinel is not None:
        await asyncio.to_thread(_unlink, retire_stale_stop_sentinel)
    follows: Any = False
    # Asked again once the grant is signed: a right lost meanwhile stores the loop with none.
    lends: Callable[[], bool] = _always
    if source == "dashboard":
        follows = True  # The owner's own route.
    elif source == "mcp-directive":
        from kiro_crew.channel_host import wake_rights

        # As the issuing turn had it when the directive reached the authorizer.
        follows = arm["follows"] if "follows" in arm else wake_rights.setter_follows(slot)
        lends = functools.partial(_still_lends, slot, follows)
    elif source == "workflow":
        follows = arm.get("follows") is True
        lends = arm["lends"] if callable(arm.get("lends")) else _always
    replaces = own.id if own is not None else held.id if held is not None else ""
    try:
        view = await bridge.arm(
            chat,
            message,
            # Named in the arm's own write: the loop it replaces wakes nothing from then on,
            # also after a restart, until its removal lands.
            replaces=replaces,
            idle_secs=_quiet(idle_secs),
            follows=follows,
            lends=lends,
            self_armed=self_armed,
            max_cycles=int(max_cycles),
            max_runtime_secs=int(max_runtime_secs),
            stop_file=stop_sentinel_path,
            banner=banner,
            origin=_ORIGINS[str(source)],
            loop_id=svc._mint_loop_id(loop_id),
        )
    except MonitorUpdateConflict:
        raise
    except ValueError as exc:
        # Each caller answers these with their sentence (``autonudge_authz``), not a 500:
        # a chat deleted meanwhile, a store that cannot keep it, a text too long. The loop
        # it would have replaced is untouched.
        wakes = bridge._find()
        if wakes is not None and wakes._stopping:
            raise NudgeAdmissionRefused(
                SERVICE_SHUTTING_DOWN_MESSAGE, reason=NudgeAdmissionReason.SERVICE_SHUTTING_DOWN
            ) from exc
        raise MonitorUpdateConflict(str(exc)) from exc
    if own is not None:
        from kiro_crew.autonudge_service.maintenance import (
            _claim_mutation_lock,
            _maintenance_lock,
            _unclaim_mutation_lock,
        )

        # The caller holds this lock: claimed for the old engine's removal, as
        # ``remove_by_slot`` claims it.
        lock = _maintenance_lock(svc._base_dir)
        _claim_mutation_lock(lock)
        try:
            await svc._remove_unserialized(
                own.id, stop_reason="replaced", mutation_lock=lock, admission=admission
            )
        except Exception:  # noqa: BLE001 - the arm is stored; its next fire removes it
            logger.warning("AutoNudge: replaced loop %s goes at its next fire", own.id)
        finally:
            _unclaim_mutation_lock(lock)
    if held is not None:
        await bridge.retire(held.id)
    if own is not None or held is not None:
        # The new loop's frame comes after the removed one's, so the slot shows it.
        svc._emit("updated", view)
    return view


def _carried_fields(loop: NudgeLoop) -> tuple[Any, ...]:
    """What of *loop* a carry reads and a person, a fire or an edit may change meanwhile."""
    return (
        loop.active,
        loop.stopped_reason,
        loop.message,
        loop.idle_secs,
        loop.max_cycles,
        loop.max_runtime_secs,
        loop.banner,
        loop.stop_sentinel_path,
        loop.cycle_count,
        loop.last_fire_ts,
        loop.gate,
        bool(loop.judge),
        loop.monitor is not None,
        loop.default_patrol,
        loop.config_generation,
    )


def _mark(loop: NudgeLoop) -> str:
    """A digest of :func:`_carried_fields` (``LoopRow.legacy_mark``): a row that still
    matches it at a later start was not edited or run again since it was carried."""
    import hashlib

    return hashlib.sha256(repr(_carried_fields(loop)[2:]).encode()).hexdigest()[:16]


def carried_own(svc: AutoNudgeService, loop_id: str) -> bool:
    """Whether *svc*'s own loop *loop_id* was carried to a loop job (its ``legacy_id``)
    whose row could not be stopped yet: it wakes nothing beside its job, and the next
    start stops it."""
    bridges = getattr(svc, "_bridges", ())
    wakes = next((b._find() for b in bridges if isinstance(b, ScheduleBridge)), None)
    return wakes is not None and any(
        wakes.loops.row(job.id).legacy_id == loop_id for job in wakes.loops.jobs_of(None)
    )


def _always() -> bool:
    return True


def _still_lends(slot: Any, follows: Any) -> bool:
    """Whether the turn running in *slot* still gives the right *follows* it gave."""
    from kiro_crew.channel_host import wake_rights

    return not follows or wake_rights.setter_follows(slot) == follows


def _quiet(idle_secs: Any) -> int:
    """*idle_secs* in the old engine's range, as its own arm and edit clamp it."""
    from kiro_crew.autonudge_service.model import _MAX_IDLE_SECS, _MIN_IDLE_SECS

    return max(_MIN_IDLE_SECS, min(_MAX_IDLE_SECS, int(idle_secs)))


def _unlink(path: Any) -> None:
    """Blocking."""
    from pathlib import Path

    with contextlib.suppress(OSError):
        Path(path).unlink(missing_ok=True)


class ScheduleBridge:
    """The plain nudge loops of ``scheduling.loops``, as :class:`Bridge`. *find* returns the
    gateway's running :class:`~kiro_crew.scheduling.chat_wakes.ChatWakes`, or None."""

    def __init__(self, svc: AutoNudgeService, find: Callable[[], ChatWakes | None]) -> None:
        self._svc = svc
        self._find = find
        self._attached: ChatWakes | None = None
        #: The service's store is loaded, and its settling and carry at start have begun.
        self.loaded = False
        self.settling = False
        #: Loops of the service's own the settle found replaced by a newer loop job.
        self._replaced_own: set[str] = set()
        #: Copies a carry drops: their removal is no loop's removal.
        self._discarding: set[str] = set()

    async def settle(self) -> int:
        """At start, a chat holding a loop of the service's own and a loop job keeps the one
        that replaced the other (``Loops.retiring``, ``LoopRow.replaces``), else the one
        armed last, and the other is removed with a ``replaced`` stop record: what an arm
        that replaced it and stopped before its removal left. Either one whose removal
        fails wakes nothing and goes at a later fire of its own (``Loops.retire``,
        :func:`retire_own`). How many went."""
        wakes, svc = self._find(), self._svc
        if wakes is None:
            return 0
        gone = 0
        for job in list(wakes.loops.jobs_of(None)):
            view = _view(wakes, job)
            own = svc._find_by_slot(view.slot_key)
            if own is not None and wakes.loops.row(job.id).legacy_id == own.id:
                continue  # One loop, carried: :meth:`carry` finishes it.
            # A replacement either arm wrote decides; the clocks only when neither did, as
            # two arms can share a stamp (a coarse clock) or run against a clock set back.
            if wakes.loops.retiring(job.id):
                gone += await wakes.loops.retire(job.id)
            elif own is None:
                continue
            elif wakes.loops.row(job.id).replaces != own.id and own.created_ts >= job.created_ts:
                gone += await wakes.loops.retire(job.id)
            else:
                self._replaced_own.add(own.id)
                try:
                    with own_store():
                        gone += await svc.remove(own.id, stop_reason="replaced")
                except Exception:  # noqa: BLE001 - one chat's leftover must not stop the rest
                    logger.warning("AutoNudge: replaced loop %s goes at its next fire", own.id)
        return gone

    def replaces(self, loop_id: str) -> bool:
        """Whether a loop job replaced the service's own loop *loop_id* (:func:`replaced_own`)."""
        if loop_id in self._replaced_own:
            return True
        wakes = self._find()
        return wakes is not None and wakes.loops.replaced_by_job(loop_id)

    async def start(self) -> None:
        """Once per process, when both run: :meth:`settle`, then :meth:`carry`."""
        await self.settle()
        await self.carry()

    def chat_of_slot(self, slot_key: str) -> tuple[Any, Any] | None:
        """The tab *slot_key* and its conversation, once its transcript is saved."""
        from kiro_crew.scheduling.chat_wakes import conversation_of

        wakes = self._find()
        state = getattr(getattr(wakes, "_orch", None), "dashboard_state", None)
        slot = state.get_slot(slot_key) if state is not None else None
        chat = conversation_of(slot) if slot is not None else None
        return (slot, chat) if chat is not None else None

    async def arm(self, chat: Any, message: str, **fields: Any) -> NudgeLoop:
        """Store a loop job of *chat* (``Loops.add``) and its view. Raises ``ValueError``."""
        wakes = self._find()
        if wakes is None:
            raise ValueError("schedules are off now. Nothing was set.")
        made = await wakes.loops.add(
            chat, message, fields.pop("idle_secs"), unbounded=True, **fields
        )
        view = self.by_id(str(made["loop_id"]))
        assert view is not None
        return view

    async def carry(self) -> int:
        """Carry the service's running plain dashboard loops to the schedule, each with its
        id, text, quiet time, caps, count, start and deadline: the job first (its
        ``legacy_id`` names the row), then the old row stopped :data:`MOVED_REASON`. A row
        running again beside its job (resumed on an older build, or a start cut off between
        the two steps) gives the job its text and count, and is stopped again. How many."""
        wakes, svc = self._find(), self._svc
        if wakes is None:
            return 0
        from kiro_crew.scheduling.loops import MAX_CYCLES_LIMIT

        carried = 0
        for loop in list(svc._loops.values()):
            if not loop.active or not plain(loop) or loop.max_cycles > MAX_CYCLES_LIMIT:
                continue
            if replaced_own(svc, loop.id):
                continue  # Replaced by a loop job already: it goes, it does not move.
            if not switched_on() and not carried_own(svc, loop.id):
                continue  # Off: only a row carried already is finished.
            if loop.id in svc._firing:
                continue  # A wake under way: it moves at the next start, never mid-wake.
            found = self.chat_of_slot(loop.slot_key)
            if found is None:
                continue  # No saved transcript, or a closed tab: it stays where it is.
            job = next(
                (
                    j
                    for j in wakes.loops.jobs_of(None)
                    if wakes.loops.row(j.id).legacy_id == loop.id
                ),
                None,
            )
            # What a person may change on the row while it is copied: a copy of an older
            # row is dropped, and the row stays where it is until the next start.
            before = _carried_fields(loop)
            made = ""
            try:
                if job is None:
                    from kiro_crew.autonudge_selfarm import is_recorded_self_arm

                    # As the old engine's fire reads it: the stored bit and the trust record.
                    recorded = await asyncio.to_thread(is_recorded_self_arm, loop.id, loop.slot_key)
                    added = await wakes.loops.add(
                        found[1],
                        loop.message,
                        max(int(loop.idle_secs), 15),
                        # A row this build loaded running verified, so it keeps its right.
                        follows=True,
                        self_armed=loop.self_armed is True and recorded,
                        max_cycles=int(loop.max_cycles),
                        max_runtime_secs=int(loop.max_runtime_secs),
                        unbounded=True,
                        stop_file=loop.stop_sentinel_path,
                        banner=loop.banner,
                        origin="carried",
                        loop_id=loop.id,
                        legacy_id=loop.id,
                        legacy_mark=_mark(loop),
                        carried=(loop.cycle_count, loop.next_due_ts, loop.created_ts),
                    )
                    made = str(added["id"])
                elif wakes.loops.row(job.id).legacy_mark != _mark(loop):
                    # Run or edited again since it was carried (resumed on an older build):
                    # the job takes what the row has now. A row as it was carried is one a
                    # start could not stop, and only that is done now.
                    await wakes.loops.carry_again(
                        job.id, loop.message, loop.cycle_count, loop.next_due_ts, mark=_mark(loop)
                    )
                with own_store():
                    await svc.update(
                        loop.id,
                        active=False,
                        stopped_reason=MOVED_REASON,
                        precondition=lambda live: _carried_fields(live) == before,
                    )
            except (ValueError, OSError):
                # A job whose row could not be stopped runs alone: the row wakes nothing
                # beside it (:func:`carried_own`) and the next start stops it.
                logger.warning("AutoNudge: loop %s stays on its engine for now", loop.id)
                continue
            if not moved(svc._loops.get(loop.id)):
                if made:
                    # A copy, not the loop: its removal leaves the row's trust record.
                    self._discarding.add(made)
                    try:
                        await wakes.loops.cancel(made)
                    finally:
                        self._discarding.discard(made)
                logger.info("AutoNudge: loop %s changed while carried; it moves later", loop.id)
                continue
            # The row's stop shares the job's id: the job's frame comes last, so an open
            # dashboard shows the loop running, as ``route`` orders its frames. A job that
            # ended or went meanwhile told its own change: no running frame for it.
            view = self.by_id(loop.id)
            if view is not None and view.active:
                svc._emit("updated", view)
            carried += 1
        if carried:
            logger.info("AutoNudge: %d loop(s) now run on the quiet-time schedule", carried)
        return carried

    def attach(self, wakes: ChatWakes) -> None:
        """Tell the service each change of *wakes*' loops, as its own loops' changes are
        told (``AutoNudgeService._emit``)."""
        if wakes is not self._attached:
            wakes.loops.watchers.append(self._told)
            self._attached = wakes

    def _wakes(self) -> ChatWakes | None:
        wakes = self._find()
        if wakes is not None:
            self.attach(wakes)
        return wakes

    def _told(self, job: CronJob, event: str) -> None:
        wakes = self._attached
        if wakes is None:
            return
        view = _view(wakes, job)
        self._svc._emit("updated" if event == "stopped" else event, view)
        if event == "stopped" and not job.enabled and view.stopped_reason in _EXPIRED_REASONS:
            self._svc._emit("expired", view)
        if event == "removed" and job.id not in self._discarding:
            # As the old engine's removal: its self-arm record goes with it, and so does
            # the row it was carried from, stopped or not, which would wake again.
            self._svc._revoke_self_arm_for(view)
            legacy = wakes.loops.row(job.id).legacy_id
            if legacy and legacy in self._svc._loops:
                self._drop_legacy(legacy)

    def _drop_legacy(self, loop_id: str) -> None:
        async def drop() -> None:
            try:
                with own_store():
                    await self._svc.remove(loop_id)
            except Exception:  # noqa: BLE001 - hidden; the next arm on its chat drops it
                logger.warning("AutoNudge: moved row %s stays for now", loop_id)

        try:
            task = asyncio.ensure_future(drop())
        except RuntimeError:
            return
        self._svc._inflight_adds.add(task)
        task.add_done_callback(self._svc._inflight_adds.discard)

    def _job(self, loop_id: str) -> tuple[ChatWakes, CronJob] | None:
        wakes = self._wakes()
        if wakes is None:
            return None
        for job in _shown(wakes):
            if wakes.loops.row(job.id).loop_id == loop_id:
                return wakes, job
        return None

    def by_id(self, loop_id: str) -> NudgeLoop | None:
        found = self._job(loop_id)
        return _view(*found) if found is not None else None

    def by_slot(self, slot_key: str) -> NudgeLoop | None:
        """The loop of the chat whose tab is *slot_key*: the one running, else the last."""
        views = [view for view in self.views() if view.slot_key == slot_key]
        return next((view for view in views if view.active), views[-1] if views else None)

    def views(self) -> list[NudgeLoop]:
        wakes = self._wakes()
        return [_view(wakes, job) for job in _shown(wakes)] if wakes else []

    async def update(self, loop_id: str, patch: dict[str, Any]) -> NudgeLoop | None:
        found = self._job(loop_id)
        if found is None:
            return None
        wakes, job = found
        edits = {
            name: patch[name]
            for name in ("message", "idle_secs", "banner", "max_cycles", "max_runtime_secs")
            if name in patch
        }
        if edits.get("idle_secs") is not None:
            edits["idle_secs"] = _quiet(edits["idle_secs"])
        if edits:
            token = patch.get("expect_fingerprint")
            await wakes.loops.edit(job.id, **edits, expect_token=token)
        if patch.get("active") is False:
            reason = patch.get("stopped_reason") or MANUAL_STOP_REASON
            # On until its reason is on disk; a write that fails raises with it still on.
            await wakes.loops.stop(job.id, reason, saved_first=True)
        elif patch.get("active") is True and not job.enabled:
            # A finished loop (its stop file still there) or one with no reason is not
            # resumed: the old engine's update answers it unchanged too. A write that
            # fails raises.
            await wakes.loops.resume(job.id, fresh=patch.get("fresh_run") is True)
        return self.by_id(loop_id)

    async def remove(self, loop_id: str, reason: str, detail: str = "") -> NudgeLoop | None:
        found = self._job(loop_id)
        if found is None:
            return None
        wakes, job = found
        view = _view(wakes, job)
        await self._replaced_first(wakes, wakes.loops.row(job.id).replaces)
        legacy = wakes.loops.row(job.id).legacy_id
        if legacy and legacy in self._svc._loops:
            # The row it was carried from goes first: while the job is here it wakes
            # nothing, and after the job it would. Raises while it stays.
            with own_store():
                await self._svc.remove(legacy)
            if legacy in self._svc._loops:
                raise OSError("the loop's old record is not removed yet. Try again.")
        gone = await wakes.loops.cancel(job.id, reason=reason, detail=detail)
        return view if gone else None

    async def _replaced_first(self, wakes: ChatWakes, replaced: str) -> None:
        """Before a loop job that replaced the loop *replaced* goes, that loop goes: its mark
        lives in the job's row, so it never comes back as the chat's loop. Raises
        ``OSError`` while it stays."""
        if not replaced:
            return
        own = self._svc._loops.get(replaced)
        if own is not None and not moved(own):
            with own_store():
                await self._svc.remove(replaced, stop_reason="replaced")
            if replaced in self._svc._loops:
                raise OSError("the loop it replaced is not removed yet. Try again.")
            return
        other = next(
            (
                job
                for job in wakes.loops.jobs_of(None)
                if wakes.loops.row(job.id).loop_id == replaced
            ),
            None,
        )
        if other is not None and not await wakes.loops.retire(other.id):
            raise OSError("the loop it replaced is not removed yet. Try again.")

    async def retire(self, loop_id: str) -> bool:
        """Remove the loop *loop_id*, which a loop of the service's own replaced: one whose
        removal fails wakes nothing and is shown nowhere until a later fire removes it."""
        wakes = self._wakes()
        if wakes is None:
            return False
        for job in wakes.loops.jobs_of(None):
            # Hidden ones too: the arm that replaced it may have marked it already.
            if wakes.loops.row(job.id).loop_id == loop_id:
                return await wakes.loops.retire(job.id)
        return False

    async def fire_now(self, loop_id: str) -> tuple[NudgeLoop | None, str, int]:
        found = self._job(loop_id)
        if found is None:
            return None, "loop not found", 404
        wakes, job = found
        if not job.enabled:
            return None, "loop is not active", 409
        if not await wakes.loops.run_now(job.id):
            return None, "loop is already firing", 409
        return self.by_id(loop_id), "", 200

    def _slot_job(self, slot_key: str) -> tuple[ChatWakes, CronJob] | None:
        view = self.by_slot(slot_key)
        return self._job(view.id) if view is not None else None

    async def release(self, slot_key: str, *, arm: bool) -> bool:
        found = self._slot_job(slot_key)
        # Whether a hold ended is decided by the release's own write, after a hold that
        # was being written.
        return found is not None and await found[0].loops.release(found[1].id, wake=arm)

    def _later(self, slot_key: str, act: Callable[[Any, str], Any]) -> None:
        """Run *act* ``(loops, job id)`` for *slot_key*'s loop on the event loop, as the old
        engine's synchronous producers schedule theirs; nothing raises into the caller."""
        found = self._slot_job(slot_key)
        if found is None:
            return
        wakes, job = found
        try:
            task = asyncio.ensure_future(act(wakes.loops, job.id))
        except RuntimeError:
            logger.debug("AutoNudge: no event loop for %s's loop job", slot_key)
            return
        wakes._keep(task)
        # Drained by the service's shutdown as its own producers' writes are.
        self._svc._inflight_adds.add(task)
        task.add_done_callback(self._svc._inflight_adds.discard)

    def hold(self, slot_key: str) -> None:
        self._later(slot_key, lambda loops, job: loops.hold(job))

    def start_failed(self, slot_key: str) -> None:
        self._later(slot_key, lambda loops, job: loops.start_failed(job))

    async def failed(self, loop_id: str, *, spent_limit: bool = False) -> None:
        found = self._job(loop_id)
        if found is not None:
            await found[0].loops.turn_failed(found[1].id, spent_limit=spent_limit)

    def landed(self, slot_key: str) -> None:
        self._later(slot_key, lambda loops, job: loops.turn_landed(job))


def _shown(wakes: ChatWakes) -> list[CronJob]:
    """The loop jobs a reader sees: every one but those a loop of their chat replaced."""
    return [job for job in wakes.loops.jobs_of(None) if not wakes.loops.retiring(job.id)]


def _view(wakes: ChatWakes, job: CronJob) -> NudgeLoop:
    """The loop job *job* as the plain loop the popover and every reader know."""
    from kiro_crew.cron_service.schedule import compute_next_run_ts
    from kiro_crew.scheduling.loops import chat_of

    loops = wakes.loops
    row = loops.row(job.id)
    chat = chat_of(job.target_session_key)
    every = int(job.schedule.every_secs or 0)
    # The end of the last wake's turn: a run the loop skipped (held, no memory) moves the
    # engine's run time but wakes nobody, so it is no fire.
    end = wakes.idle.end(job.id) if wakes.idle is not None else 0.0
    due = max(end + every if end else 0.0, float(compute_next_run_ts(job) or 0.0))
    # Approval holds hand their time back to the budget, as the old engine moves its
    # ``created_ts`` on a release.
    start = loops._start(job, row) + row.held_secs + loops.held_for(job.id, row)
    return NudgeLoop(
        id=row.loop_id,
        slot_key=chat.tab if chat is not None else "",
        message=job.message,
        idle_secs=every,
        max_cycles=row.max_cycles,
        cycle_count=loops.wakes(job.id),
        active=job.enabled,
        # When its last wake started its turn, as the old engine stamps its fire.
        last_fire_ts=row.fired_at or end,
        created_ts=start,
        stop_sentinel_path=row.stop_file,
        goal_token=loops.goal_token(job),
        config_generation=row.generation,
        max_runtime_secs=row.max_runtime_secs,
        stopped_reason=row.stopped_reason,
        approval_stalled=row.held,
        approval_stalled_at=row.held_since,
        consecutive_start_failures=row.start_failures,
        consecutive_failed_cycles=row.failures,
        next_due_ts=due if job.enabled else 0.0,
        banner=row.banner,
        self_armed=row.self_armed,
    )
