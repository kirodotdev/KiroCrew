"""The latch that makes a sub-agent a person's own (``SubagentInfo.person_child``).

Read once, at the spawn's first entry, from the turn that asks for it: the turn holding
the parent's permit, by the class its own budget claim was made in
(``session_parts.claims.person_turn_holds``), never a flag on the key. A wake that claims
the chat while a person's turn runs reads its own class when it runs; a person's message
that claims while a wake holds the chat reads a person's. Every record a spawn builds
takes the latch (``run_record.admitting``), whichever entry starts the run, and every
re-entry carries it. The durable row carries the key only when it is true, so a row
without it, an older one included, reads False and is never read again from the parent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew import agent_budget, claims_fabric, turn_class
from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON_CHILD,
    PRIORITY_RUNNING_CHILD,
    AgentBudget,
)
from kiro_crew.messaging.link import canonical_key
from kiro_crew.start_priority import StartPriority
from kiro_crew.subagent import SubagentManager
from kiro_crew.subagent_manager.admission.types import PreparedSpawn
from kiro_crew.subagent_parts.run_record import SubagentInfo
from kiro_crew.testing.wait import await_until

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures(
    "healthy_host_memory", "close_subagent_managers", "runtime_fabric_on"
)

_PARENT = "dashboard:root"
_PERSON = StartPriority.FOREGROUND
_WAKE = StartPriority.BACKGROUND


@pytest.fixture
def budget(monkeypatch):
    """A roomy budget standing in for the gateway's, recording each claim's class; the
    ledger read a non-person claim makes answers "no conductor" unless a test says so."""
    fresh = AgentBudget(read_free=lambda: 64, floor=0)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", fresh)
    monkeypatch.setattr(claims_fabric, "AGENT_BUDGET", fresh)
    fresh.classes = {}  # type: ignore[attr-defined]
    fresh.conductors = set()  # type: ignore[attr-defined]
    acquire = fresh.acquire

    async def recording(key, **kwargs):
        fresh.classes[key] = kwargs.get("priority")  # type: ignore[attr-defined]
        await acquire(key, **kwargs)

    async def classify(key, backend=None):
        own = PRIORITY_CONDUCTOR if key in fresh.conductors else None  # type: ignore[attr-defined]
        return own, (key if own is not None else None), ""

    fresh.acquire = recording  # type: ignore[method-assign]
    monkeypatch.setattr(turn_class, "classify_claim", classify)
    monkeypatch.setattr(turn_class, "engine_price", lambda *a, **k: False)
    return fresh


class _Permits:
    """``SessionManager.turn_holder``: which task holds each key's turn permit."""

    def __init__(self) -> None:
        self.holder: dict[str, asyncio.Task] = {}

    def __call__(self, key: str):
        return self.holder.get(canonical_key(key))


def _manager(permits: _Permits | None = None) -> tuple[SubagentManager, _Permits]:
    """A manager whose sessions answer ``turn_holder`` from *permits* (shared when given:
    one manager per overlapping turn, so the spawn stagger never queues the second)."""
    sessions = _mock_sessions()
    permits = permits or _Permits()
    sessions.turn_holder = permits
    manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
    return manager, permits


@contextlib.asynccontextmanager
async def _turn(budget, permits: _Permits, key: str, start: StartPriority, permit=None):
    """A turn on *key*, as ``get_or_create`` runs one: its budget claim first
    (``claims._budget_claim``), then, once *permit* is set (at once when None), the
    permit; at its end the permit and its claim go."""
    task = asyncio.current_task()
    async with claims_fabric._budget_claim(key, start, cold_start=lambda: False):
        if permit is not None:
            await await_until(asyncio.ensure_future(permit.wait()), what="permit")
        permits.holder[canonical_key(key)] = task
        try:
            yield
        finally:
            permits.holder.pop(canonical_key(key), None)
    budget.release(key)


async def _run(manager: SubagentManager, task: str, **kwargs):
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn(task, **kwargs)
        assert info is not None and info.error == ""
        await manager._tasks[info.id]
    return info


def _prepare(manager: SubagentManager, task: str, **kwargs):
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        prepared = manager.prepare_spawn(task, parent_session_key=_PARENT, **kwargs)
    assert isinstance(prepared, PreparedSpawn)
    return prepared


@pytest.mark.asyncio
async def test_a_sub_agent_a_persons_turn_spawned_waits_as_the_persons(budget):
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        info = await _run(manager, "work", parent_session_key=_PARENT)
    assert info.person_child is True
    assert budget.classes[f"subagent:{info.id}"] == PRIORITY_PERSON_CHILD


@pytest.mark.asyncio
async def test_a_row_drained_after_the_persons_turn_ended_keeps_the_class(budget):
    """The latch: the person's turn has ended before the run reaches the budget."""
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        prepared = _prepare(manager, "queued work")
    assert prepared.params["_person_child"] is True
    assert prepared.record.params["_person_child"] is True
    params = {k: v for k, v in prepared.params.items() if k != "task"}
    info = await _run(manager, prepared.params["task"], **params, _from_queue=True)
    assert info.person_child is True
    assert budget.classes[f"subagent:{info.id}"] == PRIORITY_PERSON_CHILD


@pytest.mark.asyncio
@pytest.mark.parametrize("reentry", ["_from_queue", "_recovering_row"])
async def test_a_row_without_the_key_reads_false_even_in_a_persons_turn(budget, reentry):
    """An older row, or one a plain turn wrote: a drain or a restart survivor never reads
    the parent again, whoever holds the permit now."""
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        prepared = _prepare(manager, "old row")
        params = {k: v for k, v in prepared.params.items() if k not in ("task", "_person_child")}
        if reentry == "_recovering_row":
            params.pop("_preassigned_id", None)
        info = await _run(manager, prepared.params["task"], **params, **{reentry: True})
    assert info.person_child is False
    assert budget.classes[f"subagent:{info.id}"] == PRIORITY_RUNNING_CHILD


@pytest.mark.asyncio
async def test_the_row_carries_the_key_only_when_true(budget, monkeypatch):
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _WAKE):
        plain = _prepare(manager, "a wake's")
    assert "_person_child" not in plain.params and "_person_child" not in plain.record.params
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")  # the budget runs only with it on
    async with _turn(budget, permits, _PARENT, _PERSON):
        off = _prepare(manager, "fabric off")
    assert "_person_child" not in off.params and "_person_child" not in off.record.params


@pytest.mark.asyncio
@pytest.mark.parametrize("floor_lifted", [True, False], ids=["floor-lifted", "floor-on"])
@pytest.mark.parametrize("mode", ["persistent", "temporary", "incognito"])
async def test_every_entry_path_writes_the_latch_on_the_record(
    budget, monkeypatch, mode, floor_lifted
):
    """``spawn_async``: a non-persistent run with the floor lifted starts inside
    ``prepare_spawn``; a persistent one re-enters ``spawn``. Each record has the latch."""
    from kiro_crew.subagent_manager.admission.gate import _GateMixin

    monkeypatch.setattr(_GateMixin, "floor_lifted", lambda self, floor_gb: floor_lifted)
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = await manager.spawn_async("work", parent_session_key=_PARENT, _memory_mode=mode)
            assert isinstance(info, SubagentInfo) and info.error == ""
            assert info.person_child is True
            task = manager._tasks.get(info.id)
            if task is not None:
                await task
    if task is not None:
        assert budget.classes[f"subagent:{info.id}"] == PRIORITY_PERSON_CHILD


@pytest.mark.asyncio
async def test_a_wake_that_claims_during_a_persons_turn_spawns_plain_children(budget):
    """A ``[Subagent completion event]`` or a cron fire claims the chat while the person's
    turn runs, waits for the permit, and runs next: its sub-agents are plain. The person's
    own spawn during the overlap stays a person's."""
    manager, permits = _manager()
    person_running, person_may_end, permit = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen: dict[str, SubagentInfo] = {}

    async def person() -> None:
        async with _turn(budget, permits, _PARENT, _PERSON):
            person_running.set()
            await await_until(asyncio.ensure_future(person_may_end.wait()), what="person_may_end")
            seen["person"] = await _run(manager, "the person's", parent_session_key=_PARENT)
        permit.set()

    async def wake() -> None:
        await await_until(asyncio.ensure_future(person_running.wait()), what="person_running")
        async with _turn(budget, permits, _PARENT, _WAKE, permit=permit):
            seen["wake"] = await _run(
                _manager(permits)[0], "the wake's", parent_session_key=_PARENT
            )

    tasks = [asyncio.create_task(person()), asyncio.create_task(wake())]
    await await_until(asyncio.ensure_future(person_running.wait()), what="person_running")
    await asyncio.sleep(0)  # the wake claims while the person's claim is held
    assert budget._held[canonical_key(_PARENT)].claims == 2
    person_may_end.set()
    await await_until(asyncio.gather(*tasks), what="the turns")
    assert seen["person"].person_child is True
    assert seen["wake"].person_child is False


@pytest.mark.asyncio
async def test_a_chain_of_overlapping_wakes_spawns_plain_children(budget):
    manager, permits = _manager()
    running, end_person = asyncio.Event(), asyncio.Event()
    permits_in_turn = [asyncio.Event(), asyncio.Event()]
    seen: list[SubagentInfo] = []

    async def person() -> None:
        async with _turn(budget, permits, _PARENT, _PERSON):
            running.set()
            await await_until(asyncio.ensure_future(end_person.wait()), what="end_person")
        permits_in_turn[0].set()

    async def wake(n: int) -> None:
        await await_until(asyncio.ensure_future(running.wait()), what="running")
        async with _turn(budget, permits, _PARENT, _WAKE, permit=permits_in_turn[n]):
            seen.append(await _run(_manager(permits)[0], f"wake {n}", parent_session_key=_PARENT))
        if n == 0:
            permits_in_turn[1].set()

    tasks = [asyncio.create_task(person()), asyncio.create_task(wake(0))]
    tasks.append(asyncio.create_task(wake(1)))
    await await_until(asyncio.ensure_future(running.wait()), what="running")
    await asyncio.sleep(0)
    assert budget._held[canonical_key(_PARENT)].claims == 3
    end_person.set()
    await await_until(asyncio.gather(*tasks), what="the turns")
    assert [info.person_child for info in seen] == [False, False]


@pytest.mark.asyncio
async def test_a_persons_message_that_claims_while_a_wake_holds_the_chat_is_a_persons(budget):
    manager, permits = _manager()
    wake_running, end_wake, permit = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen: dict[str, SubagentInfo] = {}

    async def wake() -> None:
        async with _turn(budget, permits, _PARENT, _WAKE):
            wake_running.set()
            await await_until(asyncio.ensure_future(end_wake.wait()), what="end_wake")
            seen["wake"] = await _run(manager, "the wake's", parent_session_key=_PARENT)
        permit.set()

    async def person() -> None:
        await await_until(asyncio.ensure_future(wake_running.wait()), what="wake_running")
        async with _turn(budget, permits, _PARENT, _PERSON, permit=permit):
            mine = _manager(permits)[0]
            seen["person"] = await _run(mine, "the person's", parent_session_key=_PARENT)

    tasks = [asyncio.create_task(wake()), asyncio.create_task(person())]
    await await_until(asyncio.ensure_future(wake_running.wait()), what="wake_running")
    await asyncio.sleep(0)
    assert budget._held[canonical_key(_PARENT)].claims == 2
    end_wake.set()
    await await_until(asyncio.gather(*tasks), what="the turns")
    assert seen["wake"].person_child is False
    assert seen["person"].person_child is True


@pytest.mark.asyncio
async def test_one_task_that_runs_a_persons_turn_then_a_wake_reads_each_turns_class(budget):
    """A drain that runs several turns in one task: each claim sets that task's class
    for the key, so the wake after the person's turn spawns plain children."""
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        mine = await _run(manager, "the person's", parent_session_key=_PARENT)
    async with _turn(budget, permits, _PARENT, _WAKE):
        theirs = await _run(_manager(permits)[0], "the wake's", parent_session_key=_PARENT)
    assert mine.person_child is True and theirs.person_child is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("claimed", "named"),
    [
        ("dashboard:chat-1795681546-1", "dashboard:chat-1795681546-1"),  # a dashboard chat
        ("dashboard:chat-1795681546-2", "dashboard:chat-1795681546-2"),  # a forked chat
        ("slack:1700000000.000100", "slack:1700000000.000100"),  # a channel thread
        ("slack:1700000000.000200", "1700000000.000200"),  # its legacy bare spelling
        ("1700000000.000300", "slack:1700000000.000300"),
        ("discord:111:222", "discord:111:222"),
    ],
    ids=["dashboard", "fork", "slack-thread", "slack-named-bare", "slack-claimed-bare", "discord"],
)
async def test_a_real_claim_marks_the_key_the_permit_holder_is_read_under(budget, claimed, named):
    """Through the real ``SessionManager.get_or_create``: the task that claims is the
    permit's ``turn_owner``, and the key the claim marks is the one a spawn naming the
    chat reads. A Shared Crew member's chat, and a chat whose engine is shared, are
    dashboard chat keys claimed on this same path: sharing moves the runtime, not the
    key or the permit."""
    from real_session_manager import real_sessions

    sessions = real_sessions()
    try:
        await sessions.get_or_create(claimed, start_priority=_PERSON)
        assert sessions.turn_holder(named) is asyncio.current_task()
        assert claims_fabric.person_turn_holds(sessions, named) is True
        sessions.release(claimed)
        assert claims_fabric.person_turn_holds(sessions, named) is False  # no turn holds it
        await sessions.get_or_create(claimed, start_priority=_WAKE)
        assert claims_fabric.person_turn_holds(sessions, named) is False  # a wake's turn
        sessions.release(claimed)
    finally:
        await sessions.close_all()


@pytest.mark.asyncio
async def test_a_sub_agents_own_sub_agent_is_a_plain_child(budget):
    """Depth 1 only, even under a turn that claimed the sub-agent's key as a person's."""
    manager, permits = _manager()
    async with _turn(budget, permits, "subagent:gone01", _PERSON):
        info = await _run(manager, "nested", parent_session_key="subagent:gone01")
    assert info.person_child is False
    assert budget.classes[f"subagent:{info.id}"] == PRIORITY_RUNNING_CHILD


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "conductor", [False, True], ids=["woken-by-automation", "conductor-or-bot"]
)
async def test_a_turn_no_person_started_spawns_plain_children(budget, conductor):
    """A cron, reminder, monitor or report wake of the chat starts BACKGROUND; a
    conductor's or a Bot's own turn is a conductor's claim. Neither is a person's."""
    if conductor:
        budget.conductors.add(canonical_key(_PARENT))
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _WAKE):
        assert budget.classes[_PARENT] == (PRIORITY_CONDUCTOR if conductor else PRIORITY_BACKGROUND)
        info = await _run(manager, "work", parent_session_key=_PARENT)
    assert info.person_child is False
    assert budget.classes[f"subagent:{info.id}"] == PRIORITY_RUNNING_CHILD


@pytest.mark.asyncio
async def test_a_spawn_no_turn_holds_is_plain(budget):
    """An app's or the CLI's request while no turn holds the chat's permit."""
    manager, _permits = _manager()
    info = await _run(manager, "detached", parent_session_key=_PARENT)
    assert info.person_child is False


@pytest.mark.asyncio
async def test_with_the_fabric_off_the_latch_reads_false(budget, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")  # the budget runs only with it on
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        info = await _run(manager, "work", parent_session_key=_PARENT)
    assert info.person_child is False
    assert budget.state()["active_keys"] == 0  # the budget held nothing


@pytest.mark.asyncio
async def test_with_the_fabric_off_a_queued_row_that_holds_the_key_runs_as_mains(
    budget, monkeypatch
):
    """A row queued while the fabric was on carries ``_person_child: True``; drained by
    an off gateway it re-enters ``spawn`` with it, and runs as main runs it: a plain
    child, nothing held in the budget."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")  # the budget runs only with it on
    manager, permits = _manager()
    async with _turn(budget, permits, _PARENT, _PERSON):
        info = await _run(
            manager, "work", parent_session_key=_PARENT, _person_child=True, _from_queue=True
        )
    assert info.person_child is False
    assert budget.classes == {}  # type: ignore[attr-defined]
    assert budget.state()["active_keys"] == 0


@pytest.mark.asyncio
async def test_a_retry_keeps_the_latched_class():
    from kiro_crew.dashboard.handlers.messaging import api_spawn_retry
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    old = SimpleNamespace(
        id="a1",
        task="t",
        _raw_task="t",
        parent_session_key=_PARENT,
        agent="",
        max_turns=0,
        cwd="",
        model="",
        reasoning_effort="",
        backend=None,
        approval_mode="",
        silent=False,
        delegation={},
        include_memory=True,
        include_lessons=True,
        include_project=True,
        memory_store="",
        crew="",
        done=True,
        outcome="failed",
        depth=1,
        person_child=True,
        execution_context=ExecutionContext(None, MemoryStoreRef("default"), "template", "k"),
    )
    mgr = MagicMock()
    mgr.get.return_value = old
    mgr.spawn.return_value = SimpleNamespace(id="a2", done=False, error="")
    request = MagicMock()
    request.app = {"state": SimpleNamespace(subagents=mgr)}
    request.headers = {}
    request.match_info = {"agent_id": "a1"}
    response = await api_spawn_retry(request)
    assert response.status == 200
    assert json.loads(response.body)["id"] == "a2"
    assert mgr.spawn.call_args.kwargs["_person_child"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [None, ""], ids=["none", "empty"])
@pytest.mark.parametrize("entry", ["prepare_spawn", "spawn", "spawn_async"])
async def test_a_spawn_with_no_parent_reads_plain_and_raises_nothing(budget, entry, parent):
    """The budget on and no parent chat: each entry admits as before the class existed."""
    manager, _permits = _manager()
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        if entry == "prepare_spawn":
            got = manager.prepare_spawn("work", parent_session_key=parent)
        elif entry == "spawn":
            got = manager.spawn("work", parent_session_key=parent)
        else:
            got = await manager.spawn_async("work", parent_session_key=parent)
        task = manager._tasks.get(got.id) if isinstance(got, SubagentInfo) else None
        if task is not None:
            await await_until(task, what="the run")
    if isinstance(got, PreparedSpawn):
        assert "_person_child" not in got.params and "_person_child" not in got.record.params
    else:
        assert isinstance(got, SubagentInfo) and got.person_child is False
