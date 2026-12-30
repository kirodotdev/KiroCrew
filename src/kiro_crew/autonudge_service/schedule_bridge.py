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
(``scheduling.loops``): no build makes one of those yet.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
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
#: The waits between the settle's tries to remove a loop of the service's own that a newer
#: loop job replaced. shortcut: bounded, so a store that stays busy past them keeps both
#: loops until the next start; no caller arms such a loop job yet.
SETTLE_RETRY_SECS = (1.0, 5.0, 30.0)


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


def by_id(svc: AutoNudgeService, loop_id: str) -> Bridge | None:
    """The bridge whose loop *loop_id* is; None for one of *svc*'s own, or none."""
    if not svc._bridges or loop_id in svc._loops:
        return None
    return next((bridge for bridge in svc._bridges if bridge.by_id(loop_id) is not None), None)


def by_slot(svc: AutoNudgeService, slot_key: str) -> Bridge | None:
    """The bridge whose loop drives *slot_key*; None when *svc* has one there."""
    if not svc._bridges or svc._find_by_slot(slot_key) is not None:
        return None
    return next((bridge for bridge in svc._bridges if bridge.by_slot(slot_key) is not None), None)


def view_by_slot(svc: AutoNudgeService, slot_key: str) -> NudgeLoop | None:
    """The bridge loop that drives *slot_key*, for an entry point that would otherwise read
    *svc*'s own store alone; None when *svc* has one there."""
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
    if patch.get("judge") is not None or str(patch.get("watch") or "").strip():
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
    Once both run, a chat that holds a loop in each is settled, once
    (:meth:`ScheduleBridge.settle`)."""
    bridge = next((b for b in svc._bridges if isinstance(b, ScheduleBridge)), None)
    if bridge is None:
        bridge = ScheduleBridge(svc, find)
        svc._bridges.append(bridge)
    bridge.loaded = bridge.loaded or started
    wakes = find()
    if wakes is None:
        return
    bridge.attach(wakes)
    if bridge.loaded and not bridge.settling:
        bridge.settling = True
        try:
            task = asyncio.ensure_future(bridge.settle())
        except RuntimeError:
            return
        svc._inflight_adds.add(task)
        task.add_done_callback(svc._inflight_adds.discard)


class ScheduleBridge:
    """The plain nudge loops of ``scheduling.loops``, as :class:`Bridge`. *find* returns the
    gateway's running :class:`~kiro_crew.scheduling.chat_wakes.ChatWakes`, or None."""

    def __init__(self, svc: AutoNudgeService, find: Callable[[], ChatWakes | None]) -> None:
        self._svc = svc
        self._find = find
        self._attached: ChatWakes | None = None
        #: The service's store is loaded, and its settling at start has begun.
        self.loaded = False
        self.settling = False

    async def settle(self) -> int:
        """At start, a chat holding a loop of the service's own and a loop job keeps the one
        armed last, and the other is removed with a ``replaced`` stop record: what an arm
        that replaced it and stopped before its removal left. A loop job whose removal
        fails wakes nothing and goes at a later fire (``Loops.retire``); a loop of the
        service's own is tried again :data:`SETTLE_RETRY_SECS` apart. How many went."""
        wakes, svc = self._find(), self._svc
        if wakes is None:
            return 0
        gone = 0
        for job in list(wakes.loops.jobs_of(None)):
            view = _view(wakes, job)
            own = svc._find_by_slot(view.slot_key)
            if wakes.loops.retiring(job.id) or (
                own is not None and own.created_ts >= job.created_ts
            ):
                gone += await wakes.loops.retire(job.id)
            elif own is not None:
                gone += await self._remove_own(own.id, view.slot_key)
        return gone

    async def _remove_own(self, loop_id: str, slot_key: str) -> bool:
        for wait in (0.0, *SETTLE_RETRY_SECS):
            await asyncio.sleep(wait)
            try:
                return await self._svc.remove(loop_id, stop_reason="replaced")
            except Exception:  # noqa: BLE001 - one chat's leftover must not stop the rest
                logger.warning("AutoNudge: chat %s keeps two loops for now", slot_key)
        return False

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
        if edits:
            token = patch.get("expect_fingerprint")
            await wakes.loops.edit(job.id, **edits, expect_token=token)
        if patch.get("active") is False:
            reason = patch.get("stopped_reason") or MANUAL_STOP_REASON
            # On until its reason is on disk; a write that fails raises with it still on.
            await wakes.loops.stop(job.id, reason, saved_first=True)
        elif patch.get("active") is True and not job.enabled:
            # A finished loop (its stop file) or one with no reason is not resumed: the
            # old engine's update answers it unchanged too. A write that fails raises.
            await wakes.loops.resume(job.id, fresh=patch.get("fresh_run") is True)
        return self.by_id(loop_id)

    async def remove(self, loop_id: str, reason: str, detail: str = "") -> NudgeLoop | None:
        found = self._job(loop_id)
        if found is None:
            return None
        wakes, job = found
        view = _view(wakes, job)
        gone = await wakes.loops.cancel(job.id, reason=reason, detail=detail)
        return view if gone else None

    async def retire(self, loop_id: str) -> bool:
        """Remove the loop *loop_id*, which a loop of the service's own replaced: one whose
        removal fails wakes nothing and is shown nowhere until a later fire removes it."""
        found = self._job(loop_id)
        return found is not None and await found[0].loops.retire(found[1].id)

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
