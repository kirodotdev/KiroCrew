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
import hashlib
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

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

    async def fire_now(self, loop_id: str) -> tuple[NudgeLoop | None, str, int]: ...

    async def release(self, slot_key: str, *, arm: bool) -> bool: ...

    def hold(self, slot_key: str) -> None: ...

    def start_failed(self, slot_key: str) -> None: ...

    async def failed(self, loop_id: str) -> None: ...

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
    return await bridge.update(loop_id, patch)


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


def join_loop_jobs(svc: AutoNudgeService, find: Callable[[], ChatWakes | None]) -> None:
    """Have *svc* answer for the loop jobs of the gateway's schedule, which *find* returns
    (None until it starts), and hear their changes once it runs. Called when the service
    is built and when the schedule starts, in either order; the second call only joins
    the schedule that started."""
    bridge = next((b for b in svc._bridges if isinstance(b, ScheduleBridge)), None)
    if bridge is None:
        bridge = ScheduleBridge(svc, find)
        svc._bridges.append(bridge)
    wakes = find()
    if wakes is not None:
        bridge.attach(wakes)


class ScheduleBridge:
    """The plain nudge loops of ``scheduling.loops``, as :class:`Bridge`. *find* returns the
    gateway's running :class:`~kiro_crew.scheduling.chat_wakes.ChatWakes`, or None."""

    def __init__(self, svc: AutoNudgeService, find: Callable[[], ChatWakes | None]) -> None:
        self._svc = svc
        self._find = find
        self._attached: ChatWakes | None = None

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
        for job in wakes.loops.jobs_of(None):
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
        return [_view(wakes, job) for job in wakes.loops.jobs_of(None)] if wakes else []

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
            await wakes.loops.edit(job.id, **edits)
        if patch.get("active") is False:
            await wakes.loops.stop(job.id, patch.get("stopped_reason") or MANUAL_STOP_REASON)
        elif patch.get("active") is True and not job.enabled:
            # A finished loop (its stop file) or one with no reason is not resumed: the
            # old engine's update answers it unchanged too.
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

    def hold(self, slot_key: str) -> None:
        self._later(slot_key, lambda loops, job: loops.hold(job))

    def start_failed(self, slot_key: str) -> None:
        self._later(slot_key, lambda loops, job: loops.start_failed(job))

    async def failed(self, loop_id: str) -> None:
        found = self._job(loop_id)
        if found is not None:
            await found[0].loops.turn_failed(found[1].id)

    def landed(self, slot_key: str) -> None:
        self._later(slot_key, lambda loops, job: loops.turn_landed(job))


def _goal_token(job: CronJob) -> str:
    """What names the loop's text: it changes with the text, as ``new_goal_token`` does on
    an edit, so an edit from a stale read is refused."""
    return hashlib.sha256(f"{job.id}\0{job.message}".encode()).hexdigest()[:16]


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
        last_fire_ts=end,
        created_ts=start,
        stop_sentinel_path=row.stop_file,
        goal_token=_goal_token(job),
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
