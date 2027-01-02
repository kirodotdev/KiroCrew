# SPDX-License-Identifier: Apache-2.0
"""Which of the owner's wakes a turn in a Bot's chat works for (``dashboard.wake_lineage``)."""

from __future__ import annotations

import asyncio
from collections import Counter
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture

from kiro_crew import autonudge, crew_pause, probes, session_ledger, work_ledger
from kiro_crew.agent_sdk import background_tasks
from kiro_crew.dashboard import crew_api_owner_bot_health as bot_health
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard import (
    kas_workflow_triggers,
    mate_thread_wakes,
    owed_tabs,
    wake_lineage,
    workflow_inject,
)
from kiro_crew.dashboard.chat_utils_injected_rows import AUTOMATION_NOTICE_KIND
from kiro_crew.dashboard.handlers import kas_workflows
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.kas_workflows import router, wire
from kiro_crew.workflows.registry import RunRegistry

world = wake_tests.world

BAR = {"kind": "human_approval"}


@pytest.fixture(autouse=True)
def _own_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


def _board(world: Any) -> str:
    return session_ledger.ledger_key(world.key)


def _item(board: str, ref: str = "", worker: str = "") -> str:
    work_ledger.ensure_conductor(board)
    made = work_ledger.apply_conductor_action(
        board, "create", title="t", acceptance=BAR, wake_ref=ref
    )
    item = made["item"].item_id
    if worker:
        work_ledger.apply_conductor_action(board, "bind", item_id=item, worker_session_key=worker)
    return item


def _close(board: str, item: str) -> None:
    work_ledger.apply_conductor_action(board, "close", item_id=item, state="abandoned")


def quiet(state: Any) -> None:
    """A gateway in which no source of work (``USED_SOURCES``) has any."""
    none, no = (lambda *_a: []), (lambda *_a: False)

    async def queued(_key: str) -> int:
        return 0

    state.subagents = SimpleNamespace(
        running_agents_for=none,
        published_queued_depths=dict,
        published_queued_labels=dict,
        queued_count_or_none_async=queued,
        has_in_memory_pending_work_for=no,
        has_current_execution_for=no,
        _admission=SimpleNamespace(taskq_required_but_unavailable=lambda: None),
    )
    state.workflow_service = SimpleNamespace(registry=RunRegistry())
    for name in ("is_busy", "start_in_flight", "has_open_replay_gap", "is_compacting"):
        setattr(state.sessions, name, no)


def _worker(world: Any, key: str = "chat-w1", *, busy: bool = False) -> _ChatSlot:
    """The open chat of a worker, in a gateway where nothing else works."""
    if world.state.subagents is None:
        quiet(world.state)
    slot = world.state._slots[key] = _ChatSlot(key)
    if busy:
        world.busy(slot)
    return slot


async def _wake(world: Any) -> str:
    return await wake_lineage.turn_wake(world.state, world.slot, _board(world))


def _report_turn(world: Any, *workers: str) -> None:
    """A turn that worker reports started, as ``mate_thread_wakes._flush`` starts it."""
    world.slot._turn_generation += 1
    world.busy()
    wake_lineage.note_report_turn(world.state, world.slot, workers)


def _end(world: Any, turn_id: str = "r1") -> None:
    wake_lineage.note_turn_end(world.state, world.slot, actor="gateway", turn_id=turn_id)


@pytest.mark.asyncio
async def test_the_wakes_own_turn_and_what_continues_it_are_for_its_first_ref(world) -> None:
    await world.open()
    assert (await world.wake("a"))[0] == 202
    await world.started()
    assert await _wake(world) == "a"
    more = world.continue_after("needs_recovery")
    world.drop(more)  # the continuation runs now
    assert await _wake(world) == "a"
    world.end()
    await world.over()
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_a_turn_of_a_person_is_for_no_wake(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    world.busy()
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_a_check_worker_opened_on_a_report_is_for_the_same_wake(world) -> None:
    await world.open()
    board = _board(world)
    _close(board, _item(board, "a", "chat-w1"))
    _report_turn(world, "chat-w1")
    ref = await _wake(world)
    assert ref == "a"
    _item(board, ref, "chat-check")
    assert work_ledger.read_binding_wake("chat-check") == "a"


@pytest.mark.asyncio
async def test_reports_of_two_wakes_together_are_for_none(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _item(_board(world), "b", "chat-w2")
    _report_turn(world, "chat-w1", "chat-w2")
    assert await _wake(world) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["chat-unbound", "cron:abcd"])
async def test_a_report_of_no_wake_among_them_leaves_the_turn_for_none(world, other) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _report_turn(world, "chat-w1", other)
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_a_report_of_a_worker_now_on_another_bots_board_is_for_no_wake(world) -> None:
    await world.open()
    _item("chat-other-bot", "x", "chat-w1")
    _report_turn(world, "chat-w1")
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_a_report_turn_continued_after_compaction_keeps_its_wake(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _report_turn(world, "chat-w1")
    more = world.queue_a_continuation("r1")
    _end(world)
    world.drop(more)
    assert await _wake(world) == "a"
    _end(world, "r2")
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_the_turn_after_a_report_turn_is_for_no_wake(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _report_turn(world, "chat-w1")
    _end(world)
    world.slot._turn_generation += 1
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_the_flush_notes_the_workers_whose_reports_it_sent(world) -> None:
    """Through the real flush: what it starts for a worker's report is a report turn."""
    await world.open()
    _item(_board(world), "a", "chat-w1")
    mate_thread_wakes._record_report(world.state, world.key, "chat-w1", "Worker", "done")
    mate_thread_wakes.schedule_flush(world.state, world.key)
    await world.started()
    assert await _wake(world) == "a"


def _patrol(world: Any, monkeypatch: Any, kind: str = probes.WORK_LEDGER) -> None:
    loop = SimpleNamespace(monitor=SimpleNamespace(kind=kind))
    service = SimpleNamespace(get_by_id=lambda found: loop if found == "loop-1" else None)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    world.slot._turn_generation += 1
    world.busy()
    world.slot._running_turn = SimpleNamespace(
        _directive_self_wake=True, _directive_loop_id="loop-1"
    )
    wake_lineage.note_patrol_turn(world.state, world.slot)


@pytest.mark.asyncio
async def test_a_patrol_turn_is_for_the_one_wake_of_the_open_items(world, monkeypatch) -> None:
    """Asked at the turn's first write, so a close before the create does not hide it."""
    await world.open()
    board = _board(world)
    item = _item(board, "a", "chat-w1")
    _patrol(world, monkeypatch)
    assert await _wake(world) == "a"
    _close(board, item)
    assert await _wake(world) == "a"


@pytest.mark.asyncio
async def test_a_patrol_continued_before_it_wrote_anything_keeps_its_wake(
    world, monkeypatch
) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _patrol(world, monkeypatch)
    more = world.queue_a_continuation("p1")
    _end(world, "p1")
    world.slot._running_turn = None
    world.drop(more)
    assert await _wake(world) == "a"


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["", "b"])
async def test_a_patrol_over_mixed_items_is_for_none(world, monkeypatch, other) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _item(_board(world), other, "chat-w2")
    _patrol(world, monkeypatch)
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_a_read_of_what_runs_does_not_settle_the_turns_wake(world, monkeypatch) -> None:
    await world.open()
    board = _board(world)
    _item(board, "a", "chat-w1")
    other = _item(board, "b", "chat-w2")
    _patrol(world, monkeypatch)
    monkeypatch.setattr(wake_lineage, "session_activity", lambda _state, slot: ("turn",))
    await wake_lineage.running_wakes(world.state, world.key)
    _close(board, other)
    assert await _wake(world) == "a"


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", ["wake", "patrol"])
async def test_a_turn_that_ends_during_the_read_still_counts(world, monkeypatch, turn) -> None:
    """It may have started a worker that the list, taken before, does not hold."""
    await world.open()
    board = _board(world)
    if turn == "wake":
        assert (await world.wake("a"))[0] == 202
        await world.started()
    else:
        item = _item(board, "a")
        _patrol(world, monkeypatch)
        monkeypatch.setattr(wake_lineage, "session_activity", lambda _state, slot: ("turn",))
    real, loop = wake_lineage._wakes, asyncio.get_running_loop()

    async def ends() -> None:
        if turn == "wake":
            world.end()
            await world.over()
        else:
            assert await _wake(world) == "a"
            _close(board, item)

    def ends_meanwhile(*args: Any) -> Any:
        monkeypatch.setattr(wake_lineage, "_wakes", real)
        asyncio.run_coroutine_threadsafe(ends(), loop).result()
        return real(*args)

    monkeypatch.setattr(wake_lineage, "_wakes", ends_meanwhile)
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}


@pytest.mark.asyncio
async def test_a_loop_of_another_kind_is_for_no_wake(world, monkeypatch) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _patrol(world, monkeypatch, kind="github")
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_a_wake_that_cannot_be_read_does_not_stop_the_write(world, monkeypatch) -> None:
    await world.open()
    _report_turn(world, "chat-w1")

    def broken(*_a: Any, **_kw: Any) -> str:
        raise OSError("disk")

    monkeypatch.setattr(work_ledger, "read_bound_wake", broken)
    assert await _wake(world) == ""


@pytest.mark.asyncio
async def test_running_names_the_wakes_at_work_below_this_bot(world, monkeypatch) -> None:
    await world.open()
    board = _board(world)
    done = _item(board, "a", "chat-w1")
    _item("chat-w1", "", "chat-sub")
    _item("chat-other-bot", "x", "chat-foreign")
    _close(board, done)
    at_work: set[str] = set()
    monkeypatch.setattr(
        wake_lineage,
        "session_activity",
        lambda _state, slot: ("automation",) if slot.key in at_work else (),
    )
    for key in ("chat-w1", "chat-sub", "chat-foreign"):
        _worker(world, key)
    running = wake_lineage.running_wakes
    assert await running(world.state, world.key) == set()
    # A worker that still runs after its item closed, a worker of a worker, another Bot's.
    for key, refs in (("chat-w1", {"a"}), ("chat-sub", {"a"}), ("chat-foreign", set())):
        at_work = {key}
        assert await running(world.state, world.key) == refs, key
    # The Bot's own turn for the wake, between closing one item and opening the next.
    at_work = {world.key}
    _report_turn(world, "chat-w1")
    assert await running(world.state, world.key) == {"a"}


@pytest.mark.asyncio
async def test_a_workers_loop_counts_as_running_only_when_it_has_a_limit(
    world, monkeypatch
) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _worker(world)
    loop = autonudge.NudgeLoop(id="loop-1", slot_key="chat-w1", message="look again")
    service = SimpleNamespace(get_by_slot=lambda key: loop if key == "chat-w1" else None)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    assert await wake_lineage.running_wakes(world.state, world.key) == set()
    loop.max_cycles = 5
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}


def _store(status: str, backend: str = background_tasks.BACKEND_CLAUDE) -> Any:
    store = background_tasks.BackgroundTaskStore()
    store.upsert("sid", backend, "t1", status=status)
    store.bind("sid", "dashboard:chat-w1", None)
    store._records["sid"].ended_awaiting_wake = 0.0  # an end long past: no wake follows it
    return store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "work",
    [
        "claude_shell",
        "kas_job",
        "queued",
        "cut_turn",
        "workflow_result",
        "kiro_workflow",
        "kiro_workflow_reconnect",
        "workflow",
        "sub_agent",
        "sub_agent_waits_for_a_yes",
        "sub_agent_on_disk",
        "engine_turn",
    ],
)
async def test_a_worker_with_work_past_its_turn_is_running(world, monkeypatch, work: str) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    worker, subs = _worker(world), world.state.subagents
    monkeypatch.setattr(background_tasks, "STORE", _store(background_tasks.STATUS_COMPLETED))
    assert await wake_lineage.running_wakes(world.state, world.key) == set()
    if work == "claude_shell":
        monkeypatch.setattr(background_tasks, "STORE", _store(background_tasks.STATUS_LAUNCHED))
    elif work == "kas_job":
        running = _store(background_tasks.STATUS_RUNNING, background_tasks.BACKEND_KAS)
        monkeypatch.setattr(background_tasks, "STORE", running)
    elif work == "queued":
        worker._queue.append({"id": "q1", "text": "go on"})
    elif work == "cut_turn":  # by a restart; this start resumes it when its turn comes
        world.state._boot_resume_held = ["chat-w1"]
    elif work == "workflow_result":
        name = f"{workflow_inject.DELIVERY_TASK}dashboard:chat-w1"
        giving = SimpleNamespace(get_name=lambda: name, done=lambda: False)
        monkeypatch.setattr(world.state, "_background_tasks", (giving,))
    elif work == "kiro_workflow":
        row = {"slotKey": "chat-w1", "status": wire.STATUS_RUNNING, "driven": True}
        monkeypatch.setattr(router, "_ROUTER", SimpleNamespace(rows=lambda: [row]))
    elif work == "workflow":
        world.state.workflow_service.registry.has_pending_work_for = lambda _key: True
    elif work.startswith("sub_agent"):
        row = {"id": "a1", "awaitingSpawnApproval": work == "sub_agent_waits_for_a_yes"}
        if work == "sub_agent_on_disk":  # no depth was published for it
            subs.queued_count_or_none_async = AsyncMock(return_value=1)
        else:
            subs.running_agents_for = lambda _key: [row]
    elif work == "engine_turn":  # one the engine began: the chat shows none
        engine = SimpleNamespace(native_turn_running=lambda: True)
        monkeypatch.setattr(world.state.sessions, "get_provider", lambda _key: engine)
    else:
        monkeypatch.setattr(kas_workflow_triggers, "_RECONNECTS", Counter({"chat-w1": 1}))
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", ["tasks", "runs", "start", "task_store", "workflows"])
async def test_a_worker_is_running_when_its_work_cannot_be_told(
    world, monkeypatch, unread: str
) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _worker(world)
    store = _store(background_tasks.STATUS_COMPLETED)
    monkeypatch.setattr(background_tasks, "STORE", store)
    assert await wake_lineage.running_wakes(world.state, world.key) == set()

    def broken() -> Any:
        raise RuntimeError("no record")

    if unread == "tasks":
        monkeypatch.setattr(store, "live_session_keys", broken)
    elif unread == "runs":
        monkeypatch.setattr(router, "_ROUTER", SimpleNamespace(rows=broken))
    elif unread == "task_store":
        world.state.subagents.queued_count_or_none_async = AsyncMock(return_value=None)
    elif unread == "workflows":  # the runs of before this start are not read back yet
        world.state.workflow_service = None
    else:  # the runs of before this start are not connected again yet
        pending = SimpleNamespace(done=lambda: False)
        monkeypatch.setattr(kas_workflows, "_BOOT_RECOVERY", [pending])
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}


@pytest.mark.asyncio
async def test_a_result_that_a_persons_stop_keeps_is_not_running(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    worker = _worker(world)
    worker._reports_held = worker._pending_synthesis = True
    worker._held_reports.append({"id": "r1", "text": "done"})
    assert await wake_lineage.running_wakes(world.state, world.key) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("work", ["workflow", "sub_agent", "claude_shell"])
async def test_a_worker_whose_chat_was_closed_runs_until_its_work_ends(
    world, monkeypatch, work: str
) -> None:
    await world.open()
    quiet(world.state)
    board = _board(world)
    for conductor, ref, key in (
        (board, "a", "chat-w1"),
        (board, "b", "chat-w2"),
        ("chat-other-bot", "x", "chat-foreign"),
    ):
        _item(conductor, ref, key)
    at_work = {"dashboard:chat-w1", "dashboard:chat-foreign"}
    if work == "workflow":
        registry = world.state.workflow_service.registry
        registry.has_pending_work_for = lambda key: key in at_work
    elif work == "sub_agent":
        world.state.subagents.running_agents_for = lambda key: [{}] if key in at_work else []
    else:
        store = SimpleNamespace(
            live_session_keys=lambda: at_work, busy_session_keys=lambda: frozenset()
        )
        monkeypatch.setattr(background_tasks, "STORE", store)
    workers = ("chat-w1", "chat-w2", "chat-foreign", "a-peers-worker")
    assert world.state.get_slot("chat-w1") is None
    read: list[str] = []
    real = work_ledger.read_bound_wake
    monkeypatch.setattr(
        work_ledger, "read_bound_wake", lambda key, **kw: read.append(key) or real(key, **kw)
    )
    assert await wake_lineage.running_wakes(world.state, world.key, workers) == {"a"}
    assert "chat-w2" not in read, "a closed chat with no work costs no file"
    at_work.clear()
    assert await wake_lineage.running_wakes(world.state, world.key, workers) == set()


@pytest.mark.asyncio
async def test_workflows_that_failed_to_start_are_not_running_for_ever(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _worker(world)
    world.state.workflow_service = None
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
    world.state.workflow_startup_status = "failed"
    assert await wake_lineage.running_wakes(world.state, world.key) == set()


@pytest.mark.asyncio
async def test_the_work_of_a_worker_linked_to_a_channel_is_asked_under_that_session(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _worker(world).linked_session_key = "slack:C1:1.2"
    queued = world.state.subagents.queued_count_or_none_async = AsyncMock()
    queued.side_effect = lambda key: int(key == "slack:C1:1.2")
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}


def test_every_source_of_work_is_used_or_says_why_not() -> None:
    """A source added to the health route fails here until ``running`` has a word on it."""
    used, unused = wake_lineage.USED_SOURCES, wake_lineage.UNUSED_SOURCES
    assert sorted([*used, *unused]) == sorted(bot_health.SOURCES)
    assert all(unused.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("handed_to", ["nobody", "bot", "new_worker"])
async def test_work_that_changes_hands_during_the_read_still_counts(world, handed_to) -> None:
    await world.open()
    board = _board(world)
    _item(board, "a", "chat-w1")
    _item(board, "z", "chat-idle")
    worker = _worker(world, busy=handed_to == "nobody")
    _worker(world, "chat-idle")
    asked: list[str] = []

    async def meanwhile(key: str) -> int:
        if not asked:
            if handed_to == "nobody":
                worker.task = None
            elif handed_to == "bot":
                _report_turn(world, "chat-w1")
            else:
                _item(board, "a", "chat-w2")
                _worker(world, "chat-w2", busy=True)
        asked.append(key)
        return 0

    world.state.subagents.queued_count_or_none_async = meanwhile
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
    # A wake that is known to run is not asked about.
    idle = ["dashboard:chat-idle"]
    assert asked == (idle if handed_to == "nobody" else ["dashboard:chat-w1", *idle])


@pytest.mark.asyncio
async def test_only_this_bots_workers_are_asked_about(world) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _item("chat-other-bot", "x", "chat-foreign")
    for key in ("chat-w1", "chat-foreign", "chat-of-a-person"):
        _worker(world, key)
    queued = world.state.subagents.queued_count_or_none_async = AsyncMock(return_value=1)
    # A binding that no read works on hides nothing while its chat does nothing.
    work_ledger.binding_path("chat-of-a-person").mkdir(parents=True)
    queued.side_effect = lambda key: int(key == "dashboard:chat-w1")
    with pytest.raises(OSError):
        world.busy(world.state._slots["chat-of-a-person"])
        await wake_lineage.running_wakes(world.state, world.key)
    world.state._slots["chat-of-a-person"].task = None
    queued.reset_mock()
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
    asked = [call.args[0] for call in queued.await_args_list]
    assert asked == ["dashboard:chat-w1", "dashboard:chat-of-a-person"]


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["pause", "notice", "signed_out"])
async def test_a_queue_that_starts_nothing_is_not_running(world, monkeypatch, held: str) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    entry = {"id": "q1", "text": "go on"}
    if held == "notice":
        entry["kind"] = AUTOMATION_NOTICE_KIND
    worker = _worker(world)
    worker._queue.append(entry)
    worker._last_turn_auth_required = held == "signed_out"
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: held == "pause")
    assert await wake_lineage.running_wakes(world.state, world.key) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["pause", "signed_out"])
async def test_a_held_continuation_is_not_running_though_the_bot_has_other_work(
    world, monkeypatch, held: str
) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _report_turn(world, "chat-w1")
    world.queue_a_continuation("r1")
    _end(world)
    world.slot._turn_generation += 1
    world.busy()
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
    if held == "pause":
        monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: True)
    else:
        world.slot._last_turn_auth_required = True
        # The person's turn may be the one that signed in again.
        assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
        world.slot.task = None
        store = _store(background_tasks.STATUS_RUNNING)
        monkeypatch.setattr(background_tasks, "STORE", store)
        monkeypatch.setattr(store, "live_session_keys", lambda: {f"dashboard:{world.key}"})
    assert await wake_lineage.running_wakes(world.state, world.key) == set()


@pytest.mark.asyncio
async def test_nothing_is_told_before_the_saved_chats_are_back(world) -> None:
    await world.open()
    owed_tabs.expect(world.state)
    with pytest.raises(owed_tabs.ChatStillLoading):
        await wake_lineage.running_wakes(world.state, world.key)
    owed_tabs.end(world.state)
    assert await wake_lineage.running_wakes(world.state, world.key) == set()


def _reads_again(monkeypatch) -> list[str]:
    keys: list[str] = []

    def read_again_if_due(_state: Any, key: str) -> None:
        keys.append(key)

    monkeypatch.setattr(owed_tabs, "read_again_if_due", read_again_if_due)
    return keys


@pytest.mark.asyncio
async def test_a_worker_whose_saved_chat_was_not_read_is_running(world, monkeypatch) -> None:
    await world.open()
    board = _board(world)
    _item(board, "a", "chat-w1")
    _item(board, "b", "chat-w2")
    owed_tabs.expect(world.state)
    world.state.restoring_open_slot_keys = frozenset({"chat-w1", "chat-other"})
    for key in ("chat-w1", "chat-other"):
        owed_tabs.settle(world.state, key, owed_tabs.LOADING)
    owed_tabs.end(world.state)
    again = _reads_again(monkeypatch)
    # Only the wake of that worker: a chat of no worker here hides nothing.
    assert await wake_lineage.running_wakes(world.state, board) == {"a"}
    assert again == ["chat-w1"]
    owed_tabs.let_go(world.state, "chat-w1")
    assert await wake_lineage.running_wakes(world.state, board) == set()


@pytest.mark.asyncio
async def test_nothing_is_told_when_the_bots_own_saved_chat_was_not_read(
    world, monkeypatch
) -> None:
    await world.open()
    owed_tabs.expect(world.state)
    world.state._slots.pop(world.key)
    world.state.restoring_open_slot_keys = frozenset({world.key})
    owed_tabs.settle(world.state, world.key, owed_tabs.LOADING)
    owed_tabs.end(world.state)
    again = _reads_again(monkeypatch)
    with pytest.raises(owed_tabs.ChatStillLoading):
        await wake_lineage.running_wakes(world.state, _board(world))
    assert again == [world.key]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["nothing", "person"])
@pytest.mark.parametrize("turn", ["wake", "report"])
async def test_a_bots_queued_continuation_is_running_whatever_runs_before_it(
    world, turn: str, first: str
) -> None:
    await world.open()
    if turn == "wake":
        assert (await world.wake("a"))[0] == 202
        await world.started()
        more = world.continue_after("needs_recovery")
    else:
        _item(_board(world), "a", "chat-w1")
        _report_turn(world, "chat-w1")
        more = world.queue_a_continuation("r1")
        _end(world)
    world.slot.task = None
    if first == "person":
        world.slot._turn_generation += 1
        world.busy()
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
    # What that turn makes is for no wake all the same.
    assert await _wake(world) == ""
    world.drop(more)
    world.slot.task = None
    assert await wake_lineage.running_wakes(world.state, world.key) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("at_work", ["worker", "bot"])
async def test_a_binding_that_cannot_be_read_is_not_told_as_not_running(
    world, monkeypatch, at_work: str
) -> None:
    await world.open()
    _item(_board(world), "a", "chat-w1")
    _worker(world)
    busy = world.key if at_work == "bot" else "chat-w1"
    monkeypatch.setattr(
        wake_lineage,
        "session_activity",
        lambda _state, slot: ("turn",) if slot.key == busy else (),
    )
    _report_turn(world, "chat-w1")
    assert await wake_lineage.running_wakes(world.state, world.key) == {"a"}
    _report_turn(world, "chat-w1")
    real = work_ledger.binding_path("chat-w1")
    real.unlink()
    real.mkdir()  # there, and no read of it works
    with pytest.raises(OSError):
        await wake_lineage.running_wakes(world.state, world.key)


def test_a_binding_cycle_ends() -> None:
    _item("chat-x", "a", "chat-y")
    _item("chat-y", "", "chat-x")
    assert wake_lineage._wake_of_worker("chat-x", "chat-nobody") == ""


def test_the_owners_wake_is_the_only_wake_with_a_ref() -> None:
    """An app's wake runs in the Bot's chat too, and its ref is not the owner's."""
    state = SimpleNamespace()
    assert owner_wake.turn_ref(state, SimpleNamespace(key="k", _queue=[])) == ""
