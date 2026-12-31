"""One chat's whole spawn tree: the one read of what still works, and the stop of all of it.

A real ``SubagentManager`` on a real task store. A started run is parked, so what is
running, waiting in the window and waiting in the store alone is the test's own doing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, AsyncIterator, Iterator
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.execution_context import execution_for_store
from kiro_crew.slack import gateway as gw
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import spawn_tree
from kiro_crew.taskq import TaskStoreUnavailable
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

ROOT = "dashboard:desk"
OTHER = "dashboard:other"


@pytest.fixture
def parked() -> Iterator[None]:
    async def _park(self: SubagentManager, info: SubagentInfo) -> None:
        await asyncio.wait_for(asyncio.Event().wait(), timeout=FALLBACK_TIMEOUT_SECS)

    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch.object(SubagentManager, "_run", new=_park),
    ):
        yield


@pytest_asyncio.fixture
async def manager(parked: None) -> AsyncIterator[SubagentManager]:
    mgr = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn(), max_concurrent=1
    )
    await mgr.wait_taskq_ready()
    mgr._spawn_stagger_secs = 0.0
    mgr.reports = []  # type: ignore[attr-defined]

    async def on_done(info: SubagentInfo) -> None:
        mgr.reports.append(info.id)  # type: ignore[attr-defined]

    mgr._on_done = on_done
    yield mgr
    await mgr.cancel_all()


def _ended(mgr: SubagentManager, run: str, parent: str = ROOT) -> SubagentInfo:
    """A run of the chat that has finished its own work."""
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id=run,
        task="fan out",
        parent_session_key=parent,
        depth=1,
    )
    info.done = True
    mgr._agents[run] = info
    return info


async def _spawned(mgr: SubagentManager, parent: str = ROOT) -> SubagentInfo:
    info = mgr.spawn("work", parent_session_key=parent)
    assert info is not None
    if not info.queued:
        await async_wait_until(lambda: info.id in mgr._agents, describe=lambda: "the run's start")
    return info


def _press(mgr: SubagentManager) -> spawn_tree.TreeStop:
    return spawn_tree.TreeStop(mgr, ROOT)


async def _through(stop: spawn_tree.TreeStop) -> None:
    """Looks until one finds nothing left."""
    for _ in range(200):
        if await stop.look():
            return
        await asyncio.sleep(0.0)
    raise AssertionError("the stop does not end")


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["the window", "the store alone"])
async def test_a_helpers_own_waiting_helper_is_work_of_the_chat_and_stops_with_it(
    manager: SubagentManager, where: str
) -> None:
    other = await _spawned(manager, OTHER)  # it takes the one slot
    _ended(manager, "parent01")
    assert await spawn_tree.tree_at_work(manager, ROOT) == set()
    nested = await _spawned(manager, "subagent:parent01")
    assert nested.queued
    # Its parent is gone from memory too: only the row says whose tree it is of.
    del manager._agents["parent01"]
    if where == "the store alone":
        # As after a refill that has not read it back: the published depth names another
        # parent and the window holds nothing.
        manager._queue.clear()
    assert await spawn_tree.tree_at_work(manager, ROOT) == {nested.id}
    # A waiting row takes the bulk path, whose store phase runs on the store's own thread;
    # a single ``cancel`` of one would run it on the event loop.
    single: list[str] = []
    cancel = SubagentManager.cancel

    async def one(self: SubagentManager, run: str) -> bool:
        single.append(run)
        return await cancel(self, run)

    with patch.object(SubagentManager, "cancel", one):
        await _through(_press(manager))
    assert single == []
    assert await spawn_tree.tree_at_work(manager, ROOT) == set()
    assert await spawn_tree.tree_at_work(manager, OTHER) == {other.id}


@pytest.mark.asyncio
async def test_a_store_nobody_can_read_is_no_answer_and_no_end_of_a_stop(
    manager: SubagentManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = await _spawned(manager)
    store = manager._admission.taskq_store()
    assert store is not None
    run = store.run
    down = [True]

    async def read(call: Any, *args: Any, **kwargs: Any) -> Any:
        if down[0] and call == store.list_pending:
            raise TaskStoreUnavailable("busy")
        return await run(call, *args, **kwargs)

    monkeypatch.setattr(store, "run", read)
    with pytest.raises(TaskStoreUnavailable):
        await spawn_tree.tree_at_work(manager, ROOT)
    stop = _press(manager)
    with pytest.raises(TaskStoreUnavailable):
        await stop.look()
    # What this process could see was stopped all the same.
    assert running.done and running.user_stopped
    down[0] = False
    await _through(stop)


@pytest.mark.asyncio
async def test_a_cancel_that_fails_is_not_an_end_and_is_tried_again(
    manager: SubagentManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = await _spawned(manager)
    cancel = SubagentManager.cancel
    tries: list[str] = []

    async def failing(self: SubagentManager, run: str) -> bool:
        tries.append(run)
        if len(tries) < 5:
            raise OSError("no such process group")
        return await cancel(self, run)

    monkeypatch.setattr(SubagentManager, "cancel", failing)
    stop = _press(manager)
    assert await stop.look() is False
    assert not running.done
    await _through(stop)
    assert running.done and len(tries) >= 5


@pytest.mark.asyncio
async def test_no_report_or_follow_up_of_a_stopped_run_arrives(manager: SubagentManager) -> None:
    running = await _spawned(manager)
    ended = _ended(manager, "ended001")
    ended.pending_followups = ["and the other list"]
    watcher = asyncio.create_task(asyncio.sleep(FALLBACK_TIMEOUT_SECS))
    manager._followup_watchers[ended.id] = watcher
    manager._followup_watcher_infos[ended.id] = ended
    # The run that owes the follow-up can be gone from the list of runs.
    del manager._agents[ended.id]
    assert await spawn_tree.tree_at_work(manager, ROOT) == {running.id, ended.id}
    await _through(_press(manager))
    await asyncio.wait({watcher})
    assert watcher.cancelled() and ended.pending_followups == []
    assert manager.reports == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_once_the_chat_works_again_the_stop_owns_what_it_has(
    manager: SubagentManager,
) -> None:
    first = await _spawned(manager)
    stop = _press(manager)
    late = await _spawned(manager)
    # A start seen before the chat was let go, and placed only after it.
    _ended(manager, "old00001").done = True
    manager._starting_claim_parents["start001"] = "subagent:old00001"
    stop.close()
    assert "start001" not in stop.ids
    newer = await _spawned(manager)
    child = _ended(manager, "start001", "subagent:old00001")
    child.root_session_key = ROOT
    manager._starting_claim_parents.clear()
    await _through(stop)
    assert first.done and {first.id, late.id, child.id} <= stop.ids
    assert await spawn_tree.tree_at_work(manager, ROOT) == {newer.id}
    assert newer.id not in manager._teardown_cancelled_ids


@pytest.mark.asyncio
async def test_a_helper_that_takes_long_to_end_does_not_keep_the_stop_from_the_others(
    manager: SubagentManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = await _spawned(manager)
    unmet = await _spawned(manager)
    manager._queue.clear()  # in the store alone
    ended = asyncio.Event()
    cancel = manager.cancel

    async def slowly(run: str, **kwargs: Any) -> Any:
        await asyncio.wait_for(ended.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        return await cancel(run, **kwargs)

    monkeypatch.setattr(manager, "cancel", slowly)
    stop = _press(manager)
    look = asyncio.ensure_future(stop.look())
    try:
        await async_wait_until(lambda: unmet.id in stop.ids, describe=lambda: "the other one")
        assert not slow.done
    finally:
        ended.set()
    await look
    await _through(stop)


@pytest.mark.asyncio
async def test_a_start_that_goes_back_to_the_store_is_still_placed(
    manager: SubagentManager,
) -> None:
    _ended(manager, "old00001").root_session_key = ROOT
    manager._starting_claim_parents["start001"] = "subagent:old00001"
    stop = _press(manager)
    stop.close()
    manager._starting_claim_parents.clear()
    stop._take(spawn_tree._in_memory(manager))
    row = ("start001", "subagent:old00001", ROOT)
    assert stop._take([row], whole=True) == {"start001": "subagent:old00001"}


@pytest.mark.asyncio
async def test_what_the_stopped_turn_and_its_helpers_start_meanwhile_is_owned(
    manager: SubagentManager,
) -> None:
    owned = await _spawned(manager)
    stop = _press(manager)
    late = await _spawned(manager)
    child = await _spawned(manager, f"subagent:{owned.id}")
    await _through(stop)
    assert {owned.id, late.id, child.id} <= stop.ids
    assert await spawn_tree.tree_at_work(manager, ROOT) == set()


@pytest.mark.asyncio
async def test_another_chat_that_goes_on_with_a_helper_keeps_what_that_starts(
    manager: SubagentManager,
) -> None:
    """The child names the conversation it was started in as its parent, and its own root."""
    _ended(manager, "old00001")
    child = _ended(manager, "child001", "subagent:old00001")
    child.root_session_key, child.done = OTHER, False
    assert await spawn_tree.tree_at_work(manager, ROOT) == set()
    stop = _press(manager)
    assert "old00001" in stop.ids and child.id not in stop.ids
    child.done = True


@pytest.mark.asyncio
@pytest.mark.parametrize("place", ["running", "stopping", "starting"])
async def test_a_run_shown_twice_has_the_one_owner_its_record_names(
    manager: SubagentManager, place: str
) -> None:
    """The lists of runs that run, start or are being stopped name a parent and no root."""
    _ended(manager, "old00001")
    child = _ended(manager, "child001", "subagent:old00001")
    child.root_session_key, child.done = OTHER, False
    parent = child.parent_session_key
    if place == "running":
        task = asyncio.ensure_future(asyncio.Event().wait())
        manager._run_task_owners[task] = (child.id, parent)  # type: ignore[index]
    elif place == "stopping":
        manager._batched_stop_parents[child.id] = parent
    else:
        manager._starting_claim_parents[child.id] = parent
    assert await spawn_tree.tree_at_work(manager, ROOT) == set()
    assert await spawn_tree.tree_at_work(manager, OTHER) == {child.id}
    assert child.id not in _press(manager).ids
    if place == "running":
        task.cancel()
    manager._batched_stop_parents.clear()
    manager._starting_claim_parents.clear()
    child.done = True


@pytest.mark.asyncio
async def test_a_start_nobody_can_place_yet_is_waited_for_and_not_stopped(
    manager: SubagentManager,
) -> None:
    _ended(manager, "old00001")
    manager._starting_claim_parents["start001"] = "subagent:old00001"
    assert await spawn_tree.tree_at_work(manager, ROOT) == {"start001"}
    stop = _press(manager)
    assert not await stop.look() and "start001" not in stop.ids
    # It has a record now, and that names another chat.
    started = _ended(manager, "start001", "subagent:old00001")
    started.root_session_key, started.done = OTHER, False
    manager._starting_claim_parents.clear()
    await _through(stop)
    assert started.id not in stop.ids
    started.done = True


@pytest.mark.asyncio
@pytest.mark.parametrize("card", ["there", "dismissed"])
async def test_a_result_held_for_its_batch_goes_with_the_stop(
    manager: SubagentManager, card: str
) -> None:
    held = _ended(manager, "held0001")
    held.batch_id, held.batch_total, held._digest_held_at = "wave", 2, 5.0
    if card == "dismissed":
        manager._dismissed_held_infos[held.id] = manager._agents.pop(held.id)
    # Its report is still to come, so the run it belongs to is not over either.
    assert await spawn_tree.tree_at_work(manager, ROOT) == {held.id}
    await _through(_press(manager))
    assert held._digest_held_at == 0.0 and held._report_delivered
    assert manager._waves._expired_digest_holds(10.0**9) == []
    assert held.id in manager._teardown_cancelled_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("card", ["there", "dismissed"])
async def test_a_stop_is_not_over_while_a_process_may_still_run(
    manager: SubagentManager, monkeypatch: pytest.MonkeyPatch, card: str
) -> None:
    left = _ended(manager, "left0001")
    left._kill_unconfirmed = True
    left._reported_to_parent = True
    # Tried again; not signalled while nobody can tell whose it is; then it has ended.
    outcomes: list[Any] = ["failed", "unverified", None]
    tried: list[str] = []

    async def end(_self: Any, agent_id: str, _state: dict, *, reason: str) -> Any:
        tried.append(agent_id)
        return outcomes.pop(0)

    monkeypatch.setattr(SubagentManager, "_end_orphan_process", end)
    records: list[Any] = [None]
    monkeypatch.setattr(
        "kiro_crew.subagent.read_state", lambda _id: records.pop() if records else {"pid": 7}
    )
    stop = _press(manager)
    if card == "dismissed":
        del manager._agents[left.id]
    assert await stop.look() is False and tried == []  # its record could not be read
    assert await stop.look() is False and await stop.look() is False
    assert await stop.look() is True and await stop.look() is True
    assert tried == [left.id] * 3


@pytest.mark.asyncio
async def test_a_process_nobody_has_a_record_of_ends_the_wait_with_the_kept_chat(
    manager: SubagentManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No later look could say more, and no ask would be taken again."""
    _ended(manager, "left0001")._kill_unconfirmed = True
    monkeypatch.setattr("kiro_crew.subagent.read_state", lambda _id: None)
    stop = _press(manager)
    assert not await stop.look()
    stop.close()
    await _through(stop)


# ── the tab route: a report that was already on its way ──


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [True, False])
async def test_a_report_that_waited_for_the_tabs_turn_is_dropped_by_the_stop(
    manager: SubagentManager, stopped: bool
) -> None:
    info = _ended(manager, "late0001")
    slot = _ChatSlot("desk")
    turn = asyncio.get_running_loop().create_future()
    slot._task = turn  # type: ignore[assignment]
    state = MagicMock()
    state.get_slot = lambda _name: slot
    state._slots = {"desk": slot}
    orchestrator = SimpleNamespace(
        dashboard_state=state,
        subagent_mgr=manager,
        sessions=_mock_sessions(),
        _defer_queued_delivery=gw.GatewayOrchestrator._defer_queued_delivery,
        _park_inline=MagicMock(),
    )
    with (
        patch.object(gw, "idle_slot_admits_drain", lambda _state, _slot: False),
        patch.object(gw, "_inline_verdict", lambda *_a: (gw.INLINE_DELIVER, None)),
    ):
        route = asyncio.create_task(
            gw.GatewayOrchestrator._route_subagent_to_tab(
                orchestrator,  # type: ignore[arg-type]
                info,
                announce="late0001 finished",
                body="",
                title="",
                sub_meta={},
                carried=(info.id,),
                _flush_only=False,
                _injection_slot=slot,
                _injection_slot_name="desk",
                parent_key=ROOT,
            )
        )
        await async_wait_until(
            lambda: slot._subagent_deliveries_inflight == 1, describe=lambda: "the wait"
        )
        assert slot._pending_synthesis
        if stopped:
            manager._teardown_cancelled_ids.add(info.id)
        slot._task = None
        turn.set_result(None)
        await asyncio.wait_for(route, timeout=FALLBACK_TIMEOUT_SECS)
    assert bool(slot._queue) is not stopped
    assert slot._pending_synthesis is not stopped
    assert info._report_delivered is stopped
