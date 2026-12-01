"""Mutation pins for the spawn admission coordinator's own lines that carried no test.

These lines in ``kiro_crew.subagent_manager.admission`` (the foreign-claim refusal in
``pump.taskq_claim``, the waiting-parent count and the reserve-aware pick in
``fairness``, and the coroutine pump's parent slot yield and the wait-expiry rate
limit in ``waits``) carry invariants that no other test observes: delete any one of
them and every test that drives the coordinator stays green. This file pins them,
because their silent removal adopts a row another dispatcher holds, lifts an adaptive
squeeze for a run that waits on no child, hands the slot kept for children to a root,
yields the slot of a parent that is still working, or re-reads every waiting row on
every pump pass. Lines whose deletion an existing test already reds are left to that
test, unless that test misses the line's loosening, in which case a class here pins
the loosening; and a line whose case no product caller reaches, or whose guard
another line already enforces, is left unpinned: a pin on it would freeze dead code
instead of protecting behaviour.

``AUTOSDE.yaml``'s ``an-invariant-line-needs-a-mutation-pin`` requires each pin to
red under three mutations, not one:

1. the line DELETED,
2. the line LOOSENED to the next-weakest thing a reader might write,
3. the HEALTHY side asserted -- under a satisfied fence the claim is carried on, the
   cap is lifted, the root is picked, the parent yields, or the sweep runs.

Every class below carries all three. Each is verified by applying the mutations its
docstring names to its line and observing this file red; the counts are in the PR
description.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, Callable, Iterator
from unittest.mock import MagicMock

import pytest
from overload_fakes import (
    BLOCKING_TOOL,
    Clock,
    ManagerHarness,
    settle_store_writes,
    task_record,
)

from kiro_crew.subagent import SubagentInfo
from kiro_crew.subagent_manager.admission import FairnessSettings, SpawnAdmissionCoordinator
from kiro_crew.subagent_manager.admission import waits as waits_mod
from kiro_crew.taskq import model
from kiro_crew.taskq.waits import WaitRecord

pytestmark = [pytest.mark.usefixtures("healthy_host_memory"), pytest.mark.timeout(30)]

T0 = 1_000_000.0


@pytest.fixture
def h(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    """A factory for a real manager with its task store open; each is closed after the test."""
    import kiro_crew.subagent as subagent_mod

    monkeypatch.setattr(subagent_mod, "Stats", MagicMock())
    monkeypatch.setattr(subagent_mod, "sel", MagicMock())
    made: list[ManagerHarness] = []

    async def make(max_concurrent: int = 1, child_reserve: int = 1) -> ManagerHarness:
        hz = ManagerHarness(max_concurrent, FairnessSettings(child_reserve=child_reserve))
        made.append(hz)
        await hz.mgr.wait_taskq_ready()
        return hz

    try:
        yield make
    finally:
        for hz in made:
            hz.close()
            hz.mgr.close()


class TestAForeignClaimIsNeverAdopted:
    """``taskq_claim``'s ``if state == ADMITTED and self.taskq_lease_is_ours(agent_id):``.

    A row that is already ``admitted`` was claimed by someone. Only this process's
    own earlier claim (a stagger re-queue) is carried on under its generation; a row
    another dispatcher holds is refused, because starting it here would run one row
    twice under one generation.

    - deleted (``if state == ADMITTED:``): a row claimed by another incarnation is
      adopted under that claim's generation;
    - loosened (``taskq_lease_is_ours`` also answers true for a row with no lease
      owner): an ``admitted`` row whose lease was dropped is adopted, though no claim
      of this process took it;
    - healthy: this process's own claim is carried on at its generation, with no new
      claim.
    """

    @staticmethod
    def _admitted(hz: ManagerHarness, owner: str | None) -> int:
        hz.store.accept_one(task_record("row", session_key="dash:claim"))
        claim = hz.store.claim("row", owner=owner)
        assert claim is not None and hz.store.state_of("row") == model.ADMITTED
        return claim.generation

    @pytest.mark.asyncio
    async def test_a_row_another_dispatcher_claimed_is_refused(self, h: Callable[..., Any]) -> None:
        hz = await h()
        self._admitted(hz, owner="another-incarnation")

        answer = hz.mgr._admission.taskq_claim("row")
        assert answer == (0, False, SpawnAdmissionCoordinator.CLAIM_REFUSED)
        row = hz.store.get("row")
        assert row is not None and row.lease_owner == "another-incarnation"

    @pytest.mark.asyncio
    async def test_an_admitted_row_with_no_lease_owner_is_refused(
        self, h: Callable[..., Any]
    ) -> None:
        hz = await h()
        self._admitted(hz, owner="another-incarnation")
        assert hz.store.release_lease("row")

        answer = hz.mgr._admission.taskq_claim("row")
        assert answer == (0, False, SpawnAdmissionCoordinator.CLAIM_REFUSED)

    @pytest.mark.asyncio
    async def test_the_healthy_side_carries_this_processs_claim_on(
        self, h: Callable[..., Any]
    ) -> None:
        hz = await h()
        generation = self._admitted(hz, owner=None)

        assert hz.mgr._admission.taskq_claim("row") == (generation, True, "")
        row = hz.store.get("row")
        assert row is not None and row.generation == generation, "no second claim"


class TestOnlyAParentWaitingOnChildrenLiftsTheSqueeze:
    """``waiting_parents``'s ``record.get("state") == WAITING_CHILDREN``.

    Under an adaptive squeeze the cap is lifted to ``adaptive_floor + child_reserve``
    while a parent waits on its children, so the tree under it can progress. A run
    that yielded its slot for anything else (a dependency, an approval) has no
    children to unblock and lifts nothing.

    - deleted (``if record is not None:``): a run waiting on a dependency lifts the
      squeezed cap;
    - loosened (``state in taskq.WAITING``, any wait state): the same, and a run
      waiting on an approval lifts it too;
    - healthy: a parent waiting on its children lifts the cap by the reserve.
    """

    @staticmethod
    async def _view(h: Callable[..., Any], record: WaitRecord) -> Any:
        hz = await h(max_concurrent=4)
        assert hz.mgr.set_effective_cap(1) == 1
        waiting = SubagentInfo(id="p", task="p", parent_session_key="dash:1")
        waiting._slot_released = True
        waiting._wait_record = record.to_dict()
        hz.mgr._agents["p"] = waiting
        return hz.mgr._admission.capacity_view()

    @pytest.mark.asyncio
    async def test_a_dependency_wait_lifts_nothing(self, h: Callable[..., Any]) -> None:
        view = await self._view(h, WaitRecord.dependency("github:api", since=T0))
        assert view.waiting_parents == 0
        assert view.cap_total == 1 and view.lifted_from is None

    @pytest.mark.asyncio
    async def test_an_approval_wait_lifts_nothing(self, h: Callable[..., Any]) -> None:
        view = await self._view(h, WaitRecord.permission("approval-1", since=T0))
        assert view.waiting_parents == 0
        assert view.cap_total == 1 and view.lifted_from is None

    @pytest.mark.asyncio
    async def test_the_healthy_side_lifts_for_a_parent_waiting_on_children(
        self, h: Callable[..., Any]
    ) -> None:
        view = await self._view(h, WaitRecord.children(["c"], since=T0))
        assert view.waiting_parents == 1
        assert view.cap_total == 2 and view.lifted_from == 1 and view.roots_cap == 1


class TestAtTheReserveThePickPassesARootBy:
    """``pick_window_index``'s ``roots_ok and (...)`` term in ``eligible``, with
    ``roots_ok = view.root_slot``.

    With only the reserved slot left, the pick takes a nested entry or nothing; it
    returns None rather than a root, and the pump then tops the window up with
    nested rows only (``refill(children_only=True)``).

    - deleted (``True`` in place of ``roots_ok``): the pick hands the reserved slot
      to a root;
    - loosened (``roots_ok = view.any_slot``): the same, since any free slot counts;
    - healthy: with a root slot free the root is picked.
    """

    @staticmethod
    async def _window_with_a_root(hz: ManagerHarness, *, reserve_left_only: bool) -> None:
        parent = hz.spawn("parent", parent="dash:parent")
        await hz.settle()
        assert hz.mgr._running_count == 1
        # A nested row on disk only: pending children arm the reserve.
        hz.store.accept_one(
            task_record("nested", session_key=f"subagent:{parent.id}", parent_id=parent.id)
        )
        if not reserve_left_only:
            hz.mgr._max_concurrent = 3
        hz.mgr._queue.append({"_preassigned_id": "root", "parent_session_key": "dash:root"})

    @pytest.mark.asyncio
    async def test_only_the_reserve_left_picks_no_root(self, h: Callable[..., Any]) -> None:
        hz = await h(max_concurrent=2)
        await self._window_with_a_root(hz, reserve_left_only=True)
        view = hz.mgr._admission.capacity_view()
        assert view.reserve_active and view.any_slot and not view.root_slot

        assert hz.mgr._admission.pick_window_index(view) is None

    @pytest.mark.asyncio
    async def test_the_healthy_side_picks_the_root_with_a_root_slot_free(
        self, h: Callable[..., Any]
    ) -> None:
        hz = await h(max_concurrent=2)
        await self._window_with_a_root(hz, reserve_left_only=False)
        view = hz.mgr._admission.capacity_view()
        assert view.reserve_active and view.root_slot

        assert hz.mgr._admission.pick_window_index(view) == 0


class TestOnlyABlockingSpawnYieldsTheParentsSlot:
    """``taskq_child_registered_async``'s ``if not tool_name.endswith("spawn_sub_agents"):
    return``.

    The coroutine pump's half of the W3 rule: a parent yields its slot for a child
    only when the execution layer shows it blocked in ``spawn_sub_agents``. A parent
    that used the non-blocking ``spawn_run`` keeps running and keeps its slot. The
    sync copy in ``taskq_child_registered`` is held, deleted and loosened alike, by
    ``test_taskq_nested_propagation.py``'s ``test_non_blocking_parent_keeps_its_slot``.

    - deleted: a parent working after a non-blocking spawn yields its slot;
    - loosened (``if not tool_name:``, any in-flight tool counts): the same;
    - healthy: a parent blocked in ``spawn_sub_agents`` yields and waits on the child.
    """

    @staticmethod
    async def _parent_and_child(h: Callable[..., Any], tool: str) -> tuple[Any, Any, Any]:
        hz = await h(max_concurrent=3)
        parent = hz.spawn("parent", parent="dash:parent")
        await hz.settle()
        child = hz.child_of(parent, "child")
        await hz.settle()
        assert hz.state(child) == model.RUNNING and hz.mgr._running_count == 2
        hz.live(parent)._inflight_tool = SimpleNamespace(tool_name=tool, title="call")
        await hz.mgr._admission.taskq_child_registered_async(hz.live(child))
        await settle_store_writes(hz.store)
        return hz, hz.live(parent), child

    @pytest.mark.asyncio
    async def test_a_parent_after_a_non_blocking_spawn_keeps_its_slot(
        self, h: Callable[..., Any]
    ) -> None:
        hz, parent, _child = await self._parent_and_child(h, "@kirocrew-core/spawn_run")
        assert not parent._slot_released
        assert hz.mgr._running_count == 2
        assert hz.state(parent) == model.RUNNING

    @pytest.mark.asyncio
    async def test_the_healthy_side_yields_a_parent_blocked_on_its_children(
        self, h: Callable[..., Any]
    ) -> None:
        hz, parent, child = await self._parent_and_child(h, BLOCKING_TOOL)
        assert parent._slot_released
        assert hz.mgr._running_count == 1
        record = WaitRecord.from_dict(parent._wait_record)
        assert record is not None and record.state == model.WAITING_CHILDREN
        assert record.resume_condition.ids == [child.id]


class TestWaitDeadlinesAreSweptAtMostOncePerSecond:
    """``taskq_expire_waits_store``'s ``if now - last < 1.0: return []``.

    The pump calls the sweep on every refill and the monitor on every tick; a
    deadline is a wall-clock fact, so the ledger's full read of the waiting rows runs
    at most once a second, however often it is asked.

    - deleted: every pass re-reads every waiting row, and a deadline that passed a
      moment after the last sweep is applied on the very next pass;
    - loosened (``< 0.1``): the sweep runs ten times as often;
    - healthy: once a second has passed, the next pass applies the deadline.
    """

    @staticmethod
    async def _two_waits(
        h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> tuple[Any, Clock, Clock]:
        hz = await h()
        store_clock, mono = Clock(T0), Clock(5_000.0)
        monkeypatch.setattr(hz.store, "_clock", store_clock)
        monkeypatch.setattr(waits_mod, "_time", SimpleNamespace(monotonic=mono, time=store_clock))
        hz.mgr._taskq_last_wait_expiry = 0.0  # the sweep has not run on this clock yet
        for task_id, deadline in (("early", T0 + 10), ("late", T0 + 20)):
            hz.store.accept_one(task_record(task_id, session_key="dash:wait"))
            claim = hz.store.claim(task_id)
            assert claim is not None
            assert hz.store.transition(task_id, model.STARTING, generation=claim.generation)
            assert hz.store.transition(task_id, model.RUNNING, generation=claim.generation)
            record = WaitRecord.input(
                "call",
                since=T0,
                deadline_at=deadline,  # flake-ok: read on the store's injected Clock only
            )
            assert hz.ledger.enter(task_id, record, generation=claim.generation)
        return hz, store_clock, mono

    @pytest.mark.asyncio
    async def test_a_second_pass_within_the_second_reads_nothing(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hz, store_clock, mono = await self._two_waits(h, monkeypatch)
        store_clock.advance(15)
        assert hz.mgr._admission.taskq_expire_waits_store() == ["early"]

        store_clock.advance(10)
        mono.advance(0.5)
        assert hz.mgr._admission.taskq_expire_waits_store() == []
        assert hz.store.state_of("late") == model.WAITING_INPUT

    @pytest.mark.asyncio
    async def test_the_healthy_side_sweeps_once_the_second_has_passed(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hz, store_clock, mono = await self._two_waits(h, monkeypatch)
        store_clock.advance(15)
        assert hz.mgr._admission.taskq_expire_waits_store() == ["early"]

        store_clock.advance(10)
        mono.advance(1.0)
        assert hz.mgr._admission.taskq_expire_waits_store() == ["late"]
        assert hz.store.state_of("late") == model.FAILED


class _MonotonicAt:
    """``time`` as ``kiro_crew.subagent`` reads it, with ``monotonic()`` on *clock*."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock()

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def _sixty_percent_into_the_stagger(
    hz: ManagerHarness, monkeypatch: pytest.MonkeyPatch, mono: Clock
) -> None:
    """A 10 s stagger whose last start was 6 s ago on the pump's (injected) clock."""
    import kiro_crew.subagent as subagent_mod

    monkeypatch.setattr(subagent_mod, "time", _MonotonicAt(mono))
    hz.mgr._spawn_stagger_secs = 10.0
    hz.mgr._last_spawn_ts = mono()
    mono.advance(6.0)


@contextmanager
def _pump_rearms(hz: ManagerHarness, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Record the delays the pump re-arms itself at; every other timer runs as usual."""
    loop = asyncio.get_running_loop()
    real_call_later = loop.call_later
    delays: list[float] = []

    def _call_later(delay: float, callback: Any, *a: Any, **k: Any) -> Any:
        if callback == hz.mgr._drain_queue:
            delays.append(delay)
            return None
        return real_call_later(delay, callback, *a, **k)

    # Scoped: the loop's own ``call_later`` is back before teardown runs.
    with monkeypatch.context() as timers:
        timers.setattr(loop, "call_later", _call_later)
        yield delays


class TestTheDrainPumpHoldsAStartForTheWholeStagger:
    """``_drain_queue_sync_impl``'s ``if elapsed < self._manager._spawn_stagger_secs:``.

    At most one start per ``subagent_spawn_stagger_secs``: a slot that frees too soon
    after the last start leaves the queued row where it is and re-arms the pump at
    the interval's boundary, instead of bursting.

    - deleted (``if False:``): held by ``test_subagent_sizing.py``'s
      ``TestDrainPump::test_too_soon_does_not_pop``, and by this class;
    - loosened (``elapsed < stagger / 2``): a start 60% of the way through the
      interval is let through;
    - healthy: the pump re-arms at the remaining 40%, and once the interval has
      passed the re-armed pass starts the row.
    """

    @staticmethod
    async def _slot_freed_mid_stagger(
        h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, mono: Clock
    ) -> tuple[ManagerHarness, SubagentInfo, list[float]]:
        hz = await h()
        blocker = hz.spawn("blocker", parent="dash:stagger")
        await hz.settle()
        queued = hz.spawn("queued", parent="dash:stagger")
        assert hz.started == [blocker.id]
        _sixty_percent_into_the_stagger(hz, monkeypatch, mono)
        with _pump_rearms(hz, monkeypatch) as delays:
            await hz.end(hz.live(blocker))
        return hz, queued, delays

    @pytest.mark.asyncio
    async def test_a_slot_freed_mid_interval_does_not_start_the_row(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hz, queued, delays = await self._slot_freed_mid_stagger(h, monkeypatch, Clock(T0))

        assert queued.id not in hz.started
        assert [p.get("_preassigned_id") for p in hz.mgr._queue] == [queued.id]
        assert delays == [pytest.approx(4.0)]

    @pytest.mark.asyncio
    async def test_the_healthy_side_the_re_armed_pass_starts_the_row(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mono = Clock(T0)
        hz, queued, delays = await self._slot_freed_mid_stagger(h, monkeypatch, mono)
        assert delays == [pytest.approx(4.0)]

        mono.advance(4.0)
        hz.mgr._drain_queue()
        await hz.settle()
        assert queued.id in hz.started
        assert hz.mgr._queue == []


class TestAnApprovedStartIsReleasedOnlyAfterTheWholeStagger:
    """``_release_admitted_start_impl``'s ``if not info._admitted_shared and elapsed <
    self._manager._spawn_stagger_secs:``.

    A spawn released from its approval prompt re-enters through the pump, which
    meters it into startup under the same stagger a fresh spawn passes: released too
    soon after the last process launch, it waits and the pump re-arms at the
    interval's boundary.

    - deleted (``if False:``): no other test reds it; this class does;
    - loosened (``elapsed < stagger / 2``): a release 60% of the way through the
      interval starts at once;
    - healthy: the pump re-arms at the remaining 40%, and the re-armed pass starts it.
    """

    @staticmethod
    async def _approved_mid_stagger(
        h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, mono: Clock
    ) -> tuple[ManagerHarness, SubagentInfo, list[float]]:
        hz = await h()
        prompts: list[asyncio.Future] = []

        async def _prompt(request_id: str, description: str, parent_session_key: str = "") -> bool:
            prompts.append(asyncio.get_running_loop().create_future())
            return bool(await prompts[-1])

        hz.mgr._sessions.get_approval_policy = MagicMock(return_value="")
        hz.mgr._ctx_builder.hooks.auto_approve_subagent_spawn = False
        hz.mgr._on_spawn_approval = _prompt
        approved = hz.spawn("approved", parent="dash:approve")
        await hz.settle()
        assert len(prompts) == 1 and hz.started == []
        _sixty_percent_into_the_stagger(hz, monkeypatch, mono)
        with _pump_rearms(hz, monkeypatch) as delays:
            prompts[0].set_result(True)
            await hz.settle()
        return hz, approved, delays

    @pytest.mark.asyncio
    async def test_a_start_approved_mid_interval_waits(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mono = Clock(T0)
        hz, approved, delays = await self._approved_mid_stagger(h, monkeypatch, mono)

        assert hz.started == []
        assert [p.get("_resume_id") for p in hz.mgr._queue] == [approved.id]
        assert delays == [pytest.approx(4.0)]
        # Let the start go, so teardown finds no waiter parked on its release.
        mono.advance(4.0)
        hz.mgr._drain_queue()
        await hz.settle()

    @pytest.mark.asyncio
    async def test_the_healthy_side_the_re_armed_pass_starts_it(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mono = Clock(T0)
        hz, approved, delays = await self._approved_mid_stagger(h, monkeypatch, mono)
        assert delays == [pytest.approx(4.0)]

        mono.advance(4.0)
        hz.mgr._drain_queue()
        await hz.settle()
        assert hz.started == [approved.id]
        assert hz.mgr._queue == []


class TestADedicatedStartPassedToUnderPressureIsStillStaggered:
    """``_release_admitted_start_impl``'s ``info is not head and not info._admitted_shared
    and elapsed < self._manager._spawn_stagger_secs`` hold.

    Under the kernel memory-pressure hold the pump passes a held root at the head by
    and releases the nested start behind it instead. A head admitted to share its
    parent's runtime skipped the stagger, but the dedicated start it passes to
    launches a process, so it is spaced like any launch.

    - deleted (``False``): held by ``test_admission_gate_pressure_hold.py``'s
      ``test_a_dedicated_release_behind_a_held_shared_root_is_still_spaced``, and by
      this class;
    - loosened (``elapsed < stagger / 2``): the dedicated start 60% of the way through
      the interval is released at once;
    - healthy: the pump re-arms at the remaining 40%, and the re-armed pass releases
      the nested start while the root stays held.
    """

    @staticmethod
    async def _shared_root_ahead_of_a_dedicated_child(
        h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, mono: Clock
    ) -> tuple[ManagerHarness, SubagentInfo, SubagentInfo]:
        from kiro_crew import platform_compat

        hz = await h(max_concurrent=3)
        # A dedicated runtime of ours is running, and the kernel reports pressure.
        hz.mgr._agents["busy"] = SubagentInfo(
            id="busy", task="w", parent_session_key="sess-0", _pid=4242
        )
        monkeypatch.setattr(platform_compat, "memory_pressure_level", lambda: 2)
        loop = asyncio.get_running_loop()
        root = SubagentInfo(id="root", task="t", parent_session_key="sess-1")
        root._admitted_shared = True
        child = SubagentInfo(id="child", task="t", parent_session_key="subagent:busy")
        for info in (root, child):
            info._start_release = loop.create_future()
            hz.mgr._queue.append(
                {
                    "_resume_id": info.id,
                    "_startup_release": True,
                    "_start_info": info,
                    "parent_session_key": info.parent_session_key,
                }
            )
        _sixty_percent_into_the_stagger(hz, monkeypatch, mono)
        return hz, root, child

    @pytest.mark.asyncio
    async def test_the_dedicated_start_mid_interval_is_held(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hz, root, child = await self._shared_root_ahead_of_a_dedicated_child(
            h, monkeypatch, Clock(T0)
        )

        with _pump_rearms(hz, monkeypatch) as delays:
            assert hz.mgr._admission._release_admitted_start_impl() == "held"
        assert not child._start_release.done() and not root._start_release.done()
        assert delays == [pytest.approx(4.0)]

    @pytest.mark.asyncio
    async def test_the_healthy_side_the_re_armed_pass_releases_it(
        self, h: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mono = Clock(T0)
        hz, root, child = await self._shared_root_ahead_of_a_dedicated_child(h, monkeypatch, mono)
        with _pump_rearms(hz, monkeypatch) as delays:
            assert hz.mgr._admission._release_admitted_start_impl() == "held"
        assert delays == [pytest.approx(4.0)]

        mono.advance(4.0)
        with _pump_rearms(hz, monkeypatch):
            assert hz.mgr._admission._release_admitted_start_impl() == "released"
        assert child._start_release.done() and child._start_release.result() is True
        assert not root._start_release.done()
