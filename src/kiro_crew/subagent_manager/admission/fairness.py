"""Fairness: lanes, the child reserve, the capacity view (RFC section 6, Q5)."""

from __future__ import annotations

import asyncio as _asyncio
import functools
import logging as _logging
import time as _time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from kiro_crew.limits_off import MEMORY_GATE, arriving, gateway_lifted, lifted, unless_unshared

from .._component import ManagerComponent
from .start_backend import main_cap, spawn_backend
from .types import (
    FAIRNESS_SETTINGS_TTL_SECS,
    MEMORY_WAIT_UNTIL_KEY,
    CapacityView,
    FairnessSettings,
)

_glue_logger = _logging.getLogger("kiro_crew.subagent_manager.admission")


def _row_backend(row: Any) -> str | None:
    """The backend a queued *row* (or a spawn's own) starts on, read once and kept on it
    under ``_start_backend``. Process-local, like ``_lane``: popped before ``spawn`` and
    left out of the store row (``taskq_build_record``). The unset marker is the key's
    absence, since ``None`` is an answer."""
    if "_start_backend" not in row:
        row["_start_backend"] = spawn_backend(row.get("_execution_context"), row.get("backend"))
    return row["_start_backend"]


if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew import taskq as _taskq
    from kiro_crew.taskq import lanes as _lanes

    from ...subagent import SubagentInfo, asyncio, time


class _FairnessMixin(ManagerComponent):
    __slots__ = ()

    if TYPE_CHECKING:
        # Sibling-mixin methods this module reaches through ``self``; typing only.
        pump_off_loop: bool

        def resume_granted(self, agent_id: str) -> bool: ...

        def taskq_excluded_ids(self) -> list[str]: ...

        def taskq_store(self) -> "_taskq.TaskStore | None": ...

    # ── fairness: lanes, the child reserve, the capacity view (RFC §6, Q5) ──
    #
    # A lane is one root session's queue (automation roots share ``system``).
    # The pump picks the next lane by smooth weighted round-robin, so a
    # 1000-row fan-out from one session takes turns with another session's
    # single spawn and with cron/hook work instead of starving them. The
    # child reserve keeps the last slot(s) for nested rows and resuming
    # parents while a tree is in flight.

    def fairness_settings(self) -> FairnessSettings:
        """Config-backed knobs, cached on the manager for a short TTL."""
        cached = getattr(self._manager, "_fairness_settings", None)
        stamp = float(getattr(self._manager, "_fairness_settings_ts", 0.0) or 0.0)
        now = _time.monotonic()
        if isinstance(cached, FairnessSettings) and now - stamp < FAIRNESS_SETTINGS_TTL_SECS:
            return cached
        settings = cached if isinstance(cached, FairnessSettings) else FairnessSettings()
        try:
            from kiro_crew.config.loader import KiroCrewConfig

            settings = FairnessSettings.from_agent_config(KiroCrewConfig.load().agent)
        except Exception:
            _glue_logger.debug("fairness settings: config unreadable, keeping last", exc_info=True)
        setattr(self._manager, "_fairness_settings", settings)
        setattr(self._manager, "_fairness_settings_ts", now)
        return settings

    def set_fairness_settings(self, settings: FairnessSettings | None) -> None:
        """Install *settings* now (live reload, tests); None re-reads config next time."""
        from kiro_crew.taskq import lanes as _lanes

        if settings is None:
            setattr(self._manager, "_fairness_settings", None)
            setattr(self._manager, "_fairness_settings_ts", 0.0)
            return
        setattr(self._manager, "_fairness_settings", settings)
        # Pinned: a TTL far in the future keeps the pump from re-reading config.
        setattr(self._manager, "_fairness_settings_ts", _time.monotonic() + 1e12)
        scheduler = getattr(self._manager, "_lane_scheduler", None)
        if isinstance(scheduler, _lanes.LaneScheduler):
            scheduler.weights = settings.lane_weights

    def lane_scheduler(self) -> "_lanes.LaneScheduler":
        """The manager's one weighted round-robin state, shared by refill and pick."""
        from kiro_crew.taskq import lanes as _lanes

        scheduler = getattr(self._manager, "_lane_scheduler", None)
        settings = self.fairness_settings()
        if not isinstance(scheduler, _lanes.LaneScheduler):
            scheduler = _lanes.LaneScheduler(weights=settings.lane_weights)
            setattr(self._manager, "_lane_scheduler", scheduler)
        else:
            scheduler.weights = settings.lane_weights
        return scheduler

    def lane_for_session(self, session_key: str | None) -> str:
        """The lane a spawn from *session_key* is dispatched under.

        A ``subagent:<id>`` key resolves up the live parent chain to the root
        session (the store row is consulted for a parent that is not live);
        any other key is a root and maps by :func:`lanes.lane_key_for`.

        The dead-parent step is a SYNCHRONOUS ``store.get``, so a caller on the
        gateway loop takes it off the loop instead: the coroutine pump resolves
        every window key through :meth:`resolve_window_lanes_async` before it
        picks, and :meth:`lane_snapshot_async` does the same for its own keys.
        Reached ON the loop anyway -- an entry that joined the window during
        that resolve -- the walk stops at the key it has rather than spending
        the connection here, the way :meth:`pending_children` stops at its
        cache: this decides which lane takes the next turn, and one pass of a
        nested row counted under its own lane instead of its root's costs
        ordering, while the read costs every session on the loop the
        connection's whole busy wait. The next pass has the resolved answer,
        and the entry keeps its FIFO place either way.
        """
        from kiro_crew import taskq as _taskq
        from kiro_crew.taskq import lanes as _lanes

        key = str(session_key or "")
        seen: set[str] = set()
        while key.startswith(_lanes.SUBAGENT_PREFIX) and key not in seen:
            seen.add(key)
            parent_id = key[len(_lanes.SUBAGENT_PREFIX) :]
            live = self._manager._agents.get(parent_id)
            if live is not None:
                key = str(live.parent_session_key or "")
                continue
            store = self.taskq_store()
            rec = None
            if store is not None:
                if self.store_reads_are_off_loop_here():
                    return _lanes.lane_key_for(key)
                try:
                    rec = store.get(parent_id)
                except _taskq.TaskStoreUnavailable:
                    rec = None
            if rec is None:
                return key
            if rec.lane:
                return rec.lane
            key = rec.session_key
        return _lanes.lane_key_for(key)

    def store_reads_are_off_loop_here(self) -> bool:
        """Whether a synchronous store read on THIS thread would be a defect.

        True on a thread with a running event loop while the coroutine pump
        owns the store phases: the read belongs on the writer thread, and the
        caller here has an off-loop answer to fall back on. False on the
        writer thread and in the inline (no-loop) pump, where the synchronous
        read is the only read there is.
        """
        try:
            _asyncio.get_running_loop()
        except RuntimeError:
            return False
        return bool(type(self).pump_off_loop)

    def _resolve_lanes(self, session_keys: Iterable[str]) -> dict[str, str]:
        """The lane each of *session_keys* resolves to.

        Called on whatever thread has the store: the loop callers hand it to
        the writer thread (:meth:`resolve_window_lanes_async`), the inline pump
        runs it where it stands.
        """
        return {str(key): self.lane_for_session(key) for key in session_keys}

    def _window_lane_keys(self) -> list[str]:
        """Window entries' parent keys that still need a lane resolved.

        An entry carrying ``_lane`` needs none, and every entry the refill
        hydrates from a row carries it, so an ordinary pass resolves nothing
        and asks the store for nothing.
        """
        return sorted(
            {
                str(params.get("parent_session_key") or "")
                for params in self._manager._queue
                if not params.get("_lane")
            }
        )

    async def resolve_window_lanes_async(self) -> dict[str, str]:
        """Lanes for :meth:`_window_lane_keys`, resolved on the writer thread.

        The pick and the eviction ask :meth:`lane_of_entry` for a lane per
        window entry, and an entry with no ``_lane`` walks its parent chain
        through ``store.get``. The pump asking is a coroutine, so the walk runs
        once per pass off the loop and the answer is handed down. Nothing
        awaits between this and the pick that uses it, so the window the keys
        came from is the window that gets picked from.
        """
        keys = self._window_lane_keys()
        store = self.taskq_store()
        if store is None or not keys:
            return {}
        return dict(await store.run(self._resolve_lanes, keys))

    def lane_of_entry(
        self, params: Mapping[str, Any], resolved: Mapping[str, str] | None = None
    ) -> str:
        """The lane *params* is dispatched under. *resolved* answers from lanes
        already resolved off-loop (:meth:`lane_snapshot_async`) instead of
        walking the parent chain here."""
        lane = str(params.get("_lane") or "")
        if lane:
            return lane
        key = str(params.get("parent_session_key") or "")
        if resolved is not None and key in resolved:
            return resolved[key]
        return self.lane_for_session(key)

    @staticmethod
    def entry_is_resident_resume(params: Mapping[str, Any]) -> bool:
        """A window entry that is a RESIDENT run asking for its lane slot back.

        Not a spawn waiting to start: its run is already counted where running
        runs are. An approval-released start (``_startup_release``) also carries
        ``_resume_id`` but has not started its run, so it is not one of these.
        """
        return bool(params.get("_resume_id")) and not params.get("_startup_release")

    def resume_ready(self, row: Mapping[str, Any]) -> bool:
        """A resident run's resume (:meth:`entry_is_resident_resume`) that may take its
        slot back now: its run does not wait for main's sub-agent cap, asked as a nested
        start on the backend the run started on (its kept ``start_backend``). Where the
        gateway keeps main's auto cap nothing more is read. A held one stays queued in
        its place, and neither the pump's resume phase nor the pick hands it out."""
        if not self.entry_is_resident_resume(row):
            return False
        run = self._manager._agents.get(str(row.get("_resume_id") or ""))
        if run is None or not unless_unshared(None, 1, 0):
            return True
        return not self.waits_for_main_cap(
            {"_start_backend": run.start_backend(spawn_backend)}, True
        )

    @staticmethod
    def entry_is_child(params: Mapping[str, Any]) -> bool:
        from kiro_crew.taskq import lanes as _lanes

        return str(params.get("parent_session_key") or "").startswith(_lanes.SUBAGENT_PREFIX)

    def waiting_parents(self) -> list["SubagentInfo"]:
        """Live runs that yielded their slot to wait on children."""
        from kiro_crew import taskq as _taskq

        out = []
        for info in self._manager._agents.values():
            if info.done or not info._slot_released:
                continue
            record = info._wait_record if isinstance(info._wait_record, dict) else None
            if record is not None and record.get("state") == _taskq.WAITING_CHILDREN:
                out.append(info)
        return out

    def pending_children(self) -> int:
        """Nested rows waiting to start, in the window or store-only.

        The store half is a read the capacity snapshot needs synchronously.
        On the event loop (off-loop pump on) it comes from the cache the
        coroutine pump refreshes on the writer thread at the start of every
        pass (:meth:`refresh_pending_children_async`); inline callers read
        the store directly.
        """
        count = sum(1 for p in self._manager._queue if self.entry_is_child(p))
        store = self.taskq_store()
        # A nested row has a live parent (orphans are cancelled at boot), so
        # with no live run at all the store cannot hold one: skip the query.
        any_live = any(not info.done for info in self._manager._agents.values())
        if store is None or not any_live:
            return count
        try:
            _asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        if on_loop and type(self).pump_off_loop:
            return count + int(getattr(self._manager, "_pending_children_store", 0) or 0)
        return count + self._store_pending_children(store, self.taskq_excluded_ids())

    @staticmethod
    def _store_pending_children(store: "_taskq.TaskStore", exclude_ids: list[str]) -> int:
        from kiro_crew import taskq as _taskq

        try:
            lanes = store.pending_lanes(
                _taskq.KIND_SUBAGENT, exclude_ids=exclude_ids, children_only=True
            )
        except _taskq.TaskStoreUnavailable:
            return 0
        return sum(lanes.values())

    async def ensure_coordinator_async(self) -> None:
        """Build the dependency coordinator on the writer thread when it does
        not exist yet: its one-time ``rebuild`` reads the waiting rows, and
        the first loop-side caller should not pay for that on the loop."""
        store = self.taskq_store()
        if (
            store is None
            or getattr(self._manager, "_taskq_dependency_coordinator", None) is not None
        ):
            return
        await store.run(self._manager.dependency_coordinator)

    async def refresh_pending_children_async(self) -> None:
        """Refresh the store half of :meth:`pending_children` on the writer thread."""
        store = self.taskq_store()
        if store is None:
            return
        exclude = self.taskq_excluded_ids()
        value = await store.run(self._store_pending_children, store, exclude)
        setattr(self._manager, "_pending_children_store", int(value))

    def capacity_view(self) -> CapacityView:
        """Read the cap, the running count and the child reserve as one snapshot."""
        settings = self.fairness_settings()
        cap = int(self._manager._max_concurrent)
        running = int(self._manager._running_count)
        waiting = len(self.waiting_parents())
        lifted_from: int | None = None
        if waiting and settings.child_reserve > 0:
            # Honour the reserve under an adaptive squeeze: never above the
            # user's ceiling, and only when a controller has lowered the cap
            # (a cap set by the user or a test is not lifted).
            adaptive = getattr(self._manager, "_adaptive_cap", None)
            ceiling = int(getattr(self._manager, "_user_max_concurrent", cap) or cap)
            if adaptive is not None:
                floor_with_reserve = min(ceiling, settings.adaptive_floor + settings.child_reserve)
                if floor_with_reserve > cap:
                    lifted_from = cap
                    cap = floor_with_reserve
        # The reserve is for STARTS that unblock a tree: nested rows waiting to
        # start and resumes waiting for a slot. A parent that merely waits
        # while its children run reserves nothing -- unrelated work fills the
        # cap (RFC §14.3: siblings and other sessions keep going).
        # An approval-released start (``_startup_release``) is resident too but
        # already holds its slot: it waits on the in-startup bound, not on a
        # slot, so it does not arm the reserve.
        reserve_active = settings.child_reserve > 0 and (
            any(self.entry_is_resident_resume(p) for p in self._manager._queue)
            or self.pending_children() > 0
        )
        return CapacityView(
            cap_total=cap,
            running=running,
            child_reserve=settings.child_reserve,
            reserve_active=reserve_active,
            waiting_parents=waiting,
            lifted_from=lifted_from,
        )

    def root_may_start(self) -> bool:
        """Whether a depth-0 spawn may take a slot right now (the reserve honoured)."""
        return self.capacity_view().root_slot

    def root_start_ok(self, row: Any, child: bool = False) -> bool:
        """:meth:`root_may_start` for a root (a *child* may take the reserve), and room
        under main's sub-agent cap for the backend the spawn *row* starts on
        (:meth:`waits_for_main_cap`)."""
        return (child or self.root_may_start()) and not self.waits_for_main_cap(row, child)

    def waits_for_main_cap(self, row: Any, child: bool, memo: dict | None = None) -> bool:
        """Whether a start waits for main's sub-agent cap (``main_cap``): the capacity
        view read at that cap, so a root keeps main's child reserve (``root_slot``) and a
        nested start takes any slot (``any_slot``), as on main. Only main-capped runs
        count against it: a running sub-agent that is not (KAS, ``main_cap`` None) is
        bounded by the gateway's own cap alone, so it never holds a main-capped start.

        Never where the gateway keeps main's auto cap (``unless_unshared``: the fabric
        off, a claude or codex gateway), which its own cap already holds. *memo*, one per
        pick, reads that test, each start backend's cap, the running walk and the view
        once for every row the pick asks about. *row* (a queued row, or the spawn's own)
        keeps its start backend (:func:`_row_backend`)."""
        memo = {} if memo is None else memo
        if "capped" not in memo:
            memo["capped"] = unless_unshared(None, 1, 0) and functools.cache(main_cap)
        if not memo["capped"]:
            return False
        cap = memo["capped"](_row_backend(row))
        if not cap:
            return False
        if "free" not in memo:
            memo["view"] = self.capacity_view()
            memo["free"] = sum(
                not (run.done or run.queued or run._slot_released)
                and memo["capped"](run.start_backend(spawn_backend)) is None
                for run in self._manager._agents.values()
            )
        view = replace(memo["view"], cap_total=cap, lifted_from=None)
        view = replace(view, running=view.running - memo["free"])
        return not (view.any_slot if child else view.root_slot)

    def floor_lifted_for(self, execution: Any, backend: str | None) -> bool:
        """``floor_lifted`` judged for the backend the spawn starts on."""
        with arriving(spawn_backend(execution, backend)):
            return bool(self.floor_lifted())  # type: ignore[attr-defined]

    def pressure_for(
        self,
        memo: dict,
        execution: Any,
        backend: str | None,
        floor_gb: float | None = None,
        row: Any = None,
    ) -> int | None:
        """The pressure hold's level for a root start on its own backend, read once per
        backend in *memo* (a pump pass keeps one). Not read where that backend's floor
        is lifted, so a KAS start leaves the gateway-wide episode and held rows alone.
        Where the gateway lifts no floor (the fabric off, a claude or codex gateway) no
        arrival can (``arriving`` only takes lifts away): every start reads the hold, once.
        A queued *row* answers with its kept start backend (:func:`_row_backend`)."""
        if "lifts" not in memo:
            memo["lifts"] = gateway_lifted(MEMORY_GATE)
        start_backend = None
        if memo["lifts"]:
            start_backend = (
                _row_backend(row) if row is not None else spawn_backend(execution, backend)
            )
        if start_backend not in memo:
            with arriving(start_backend):
                read = not lifted(MEMORY_GATE)
                memo[start_backend] = (
                    self._manager._memory_pressure_hold(floor_gb=floor_gb) if read else None
                )
        return memo[start_backend]

    def pick_window_index(
        self,
        view: CapacityView | None = None,
        *,
        lanes: Mapping[str, str] | None = None,
        root_held: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> int | None:
        """Which ``_queue`` entry the pump takes next, or None when none may start.

        Order: a queued resume (front, FIFO among resumes), then the weighted
        round-robin over lanes among eligible entries. With only the reserve
        left, eligible means nested; with no slot at all, nothing is.

        *lanes* answers the per-entry lane from a resolution the caller made
        off the loop (:meth:`resolve_window_lanes_async`); without it the lane
        of an entry that carries none is walked here, which only an inline
        (no-loop) caller may pay for.

        *root_held* answers, for a root entry that could otherwise start, whether
        the kernel memory-pressure hold keeps it waiting; a nested entry never
        asks it, and neither does a floor wait (``MEMORY_WAIT_UNTIL_KEY``),
        which the gate re-checks against the floor before the hold.
        """
        queue = self._manager._queue
        if not queue:
            return None
        view = view or self.capacity_view()
        if not view.any_slot:
            return None
        for idx, params in enumerate(queue):
            if self.resume_ready(params):
                return idx
        roots_ok = view.root_slot
        now = _time.monotonic()
        memo: dict = {}

        def eligible(params: Mapping[str, Any]) -> bool:
            # A released start is never picked here: the pump's own phase
            # (``_release_admitted_start_impl``) meters it, ahead of this pick.
            # Nor is a memory wait before its admit wait has passed.
            return (
                not params.get("_startup_release")
                and not self.entry_is_resident_resume(params)  # a held one waits in its place
                and float(params.get(MEMORY_WAIT_UNTIL_KEY) or 0.0) <= now
                and not self.waits_for_main_cap(params, self.entry_is_child(params), memo)
                and (
                    self.entry_is_child(params)
                    or (
                        roots_ok
                        and (
                            root_held is None
                            # A floor wait is re-checked against the floor
                            # first; the hold is the gate's to decide after it,
                            # so the pick never starts a pressure clock for it.
                            or MEMORY_WAIT_UNTIL_KEY in params
                            or not root_held(params)
                        )
                    )
                )
            )

        def lane_of(params: Mapping[str, Any]) -> str:
            return self.lane_of_entry(params, lanes)

        return self.lane_scheduler().pick_index(queue, lane_of=lane_of, eligible=eligible)

    def arm_memory_wait(self, until: float) -> None:
        """Re-pump once a memory wait's not-before stamp (*until*,
        ``MEMORY_WAIT_UNTIL_KEY``) has passed.

        The stamp and :meth:`pick_window_index` read ``time.monotonic``, but a
        loop timer may run its handle up to one clock tick EARLY (asyncio runs
        whatever falls due within its clock resolution, 15.6 ms on Windows). A
        pump woken before the stamp skips the entry and arms nothing, so the
        wait would strand until some unrelated edge. The wake is armed one
        tick past the stamp, and one that still finds the stamp ahead re-arms
        for the rest instead of draining.
        """
        try:
            loop = _asyncio.get_event_loop()
        except RuntimeError:
            return  # no running loop (sync/test context)
        tick = _time.get_clock_info("monotonic").resolution

        def _wake() -> None:
            remaining = until - _time.monotonic()
            if remaining > 0:
                loop.call_later(remaining + tick, _wake)
            else:
                self._manager._drain_queue()

        loop.call_later(max(0.0, until - _time.monotonic()) + tick, _wake)

    def lane_snapshot(self) -> dict[str, Any]:
        """Per-lane queue depth and running count with the scheduler's balance.

        Inline variant (sync callers): the store steps run on the calling
        thread. :meth:`lane_snapshot_async` runs the same steps with every
        store read on the writer thread.
        """
        store = self.taskq_store()
        if store is None:
            return self._lane_snapshot_from({}, {})
        pending, resolved = self._store_lane_reads(store, self.taskq_excluded_ids(), [])
        return self._lane_snapshot_from(pending, resolved)

    async def lane_snapshot_async(self) -> dict[str, Any]:
        """:meth:`lane_snapshot` for an event-loop caller.

        Both store halves run on the writer thread -- the rows waiting per lane
        and the lane a session key with a dead parent resolves to --
        while the window, the live runs and the scheduler balance are read on
        the caller's loop (:meth:`refresh_pending_children_async`'s shape).
        """
        store = self.taskq_store()
        if store is None:
            return self._lane_snapshot_from({}, {})
        pending, resolved = await store.run(
            self._store_lane_reads,
            store,
            self.taskq_excluded_ids(),
            self._lane_session_keys(),
        )
        return self._lane_snapshot_from(pending, resolved)

    def _store_lane_reads(
        self, store: "_taskq.TaskStore", exclude_ids: list[str], session_keys: list[str]
    ) -> tuple[dict[str, int], dict[str, str]]:
        """The store half of :meth:`lane_snapshot`: rows waiting per lane, and
        the lane each of *session_keys* resolves to."""
        from kiro_crew import taskq as _taskq

        try:
            pending = dict(store.pending_lanes(_taskq.KIND_SUBAGENT, exclude_ids=exclude_ids))
        except _taskq.TaskStoreUnavailable:
            pending = {}
        return pending, self._resolve_lanes(session_keys)

    def _lane_session_keys(self) -> list[str]:
        """The session keys :meth:`lane_snapshot` has to resolve to a lane.

        Read on the caller's thread: the window and the live runs are loop
        state. An entry that already carries ``_lane`` needs no resolution.
        """
        keys = set(self._window_lane_keys())
        keys.update(
            str(info.parent_session_key or "")
            for info in list(self._manager._agents.values())
            if not info.done
        )
        return sorted(keys)

    def _lane_snapshot_from(
        self, pending: Mapping[str, int], resolved: Mapping[str, str]
    ) -> dict[str, Any]:
        """Assemble the snapshot from the store half *pending* / *resolved*."""
        settings = self.fairness_settings()
        scheduler = self.lane_scheduler()
        lanes: dict[str, dict[str, Any]] = {}

        def bucket(lane: str) -> dict[str, Any]:
            return lanes.setdefault(
                lane,
                {"queued": 0, "running": 0, "waiting": 0, "weight": scheduler.weight_of(lane)},
            )

        def lane_of_key(session_key: str) -> str:
            key = str(session_key or "")
            return resolved[key] if key in resolved else self.lane_for_session(key)

        for params in self._manager._queue:
            # A resident run's resume is counted below, as its live info.
            if self.entry_is_resident_resume(params):
                continue
            bucket(self.lane_of_entry(params, resolved))["queued"] += 1
        for lane, n in pending.items():
            bucket(lane)["queued"] += n
        for info in list(self._manager._agents.values()):
            if info.done:
                continue
            b = bucket(lane_of_key(info.parent_session_key))
            if info._slot_released:
                b["waiting"] += 1
            else:
                b["running"] += 1
        return {
            "lanes": lanes,
            "credit": scheduler.snapshot(),
            "capacity": self.capacity_view().to_dict(),
            "child_reserve": settings.child_reserve,
        }

    async def wait_resume_granted(self, agent_id: str, *, timeout: float) -> bool:
        """Await the slot grant for a yielded run; True when it holds its slot.

        Event-driven, not polled: :meth:`resume_grant` sets the per-run event.
        Answers True at once for a run that never yielded or is unknown here
        (nothing to hold for), False when *timeout* passes first.
        """
        info = self._manager._agents.get(agent_id)
        if info is None or info.done or self.resume_granted(agent_id):
            return True
        event = getattr(info, "_resume_event", None)
        if not isinstance(event, _asyncio.Event):
            event = _asyncio.Event()
            info._resume_event = event
        if self.resume_granted(agent_id):
            return True
        try:
            await _asyncio.wait_for(event.wait(), timeout=max(0.0, float(timeout)))
        except _asyncio.TimeoutError:
            return self.resume_granted(agent_id)
        return True
