"""The spawn queue works with the runtime fabric on and a stored memory floor.

With the switch on, the spawn memory floor is lifted by default where chats share
a process, down to main's danger line (``fabric_engine_capacity``): a host short of
memory but above that line defers no spawn. An owner who stores
``agent.spawn_min_memory_gb`` gets the whole floor back
(``gate_execution.floor_lifted``, judged on the floor the gate loads). This file runs
the five queue groups on that
path: the queued-depth reconcile, ``spawn_release`` on a queued row, the max-wait
bound, a re-check held mid-flight, and task-queue admission. Each case defers a
spawn, queues it, re-checks it and releases it (or ends it at the bound), reusing
the helpers of main's own tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from member_memory_helpers import env as _member_env
from queue_depth_reconcile_helpers import (
    _PARENT,
    _card,
    _close,
    _defer,
    _depths,
    _manager,
    _record,
    _settle,
    _store_waiting,
)
from test_spawn_release_queued import PARENT
from test_spawn_release_queued import _close as _close_released
from test_spawn_release_queued import _deferring_manager, _release
from test_subagent_queue_max_wait import (
    _ADMIT,
    QUEUED_WAIT_EXPIRED_TEXT,
    _expired_reports,
    _harness,
    _recheck,
    _reload_bound,
)
from test_subagent_rechecked_entry_pending import PARENT as RECHECK_PARENT
from test_subagent_rechecked_entry_pending import (
    _window_depth,
    held_recheck,
)

import kiro_crew.subagent as subagent_mod
from kiro_crew import limits_off, taskq
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.subagent import SubagentManager
from kiro_crew.taskq import model
from kiro_crew.testing.wait import await_until

pytestmark = [
    pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers"),
    pytest.mark.xdist_group("runtime_fabric_queue_on"),
]

#: Not the shipped default, so the gate reads it as the owner's choice.
_STORED_FLOOR_GB = KiroCrewConfig().agent.spawn_min_memory_gb + 1.5


def _store_floor(home: Path) -> None:
    """Write the floor into *home*'s ``config.json`` and check the scene is the one under test."""
    body = {"agent": {"spawn_min_memory_gb": _STORED_FLOOR_GB}}
    (home / "config.json").write_text(json.dumps(body), encoding="utf-8")
    _invalidate_config_cache()
    assert limits_off.lifted(limits_off.MEMORY_GATE), "fixture: the default lift is in force"
    assert not _floor_lifted(), "fixture: the stored floor is back"


def _floor_lifted() -> bool:
    """Whether the spawn gate lifts the floor it loads (``gate_execution.floor_lifted``)."""
    from kiro_crew.subagent_manager.admission import gate_execution

    floor = KiroCrewConfig.load().agent.spawn_min_memory_gb
    return gate_execution.floor_lifted(None, floor)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def stored_floor(runtime_fabric_on, _floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The switch on and the floor stored in the owner's ``config.json``.

    Says out loud that the scene is the one under test: the default lift of the memory
    gate is in force, and the stored value takes the floor back.
    """
    home = tmp_path / "queue-on-home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    _store_floor(home)
    yield
    _invalidate_config_cache()


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_without_a_stored_floor_nothing_is_deferred(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reading_lands: None
) -> None:
    """The control: a host below the gate's floor and above main's danger line, with
    nothing stored, defers no spawn. At or below the line the floor holds as on main."""
    from kiro_crew.agent_budget import AGENT_BUDGET

    def short_above_the_line(*_args: object, **_kwargs: object) -> tuple[bool, float]:
        return False, 2.5

    home = tmp_path / "bare-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(json.dumps({"agent": {}}), encoding="utf-8")
    _invalidate_config_cache()
    assert _floor_lifted()
    # Windows' reading of the danger line goes past the patched check below.
    monkeypatch.setattr(subagent_mod, "_available_memory_gb", lambda *_a, **_k: 2.5)
    mgr = await _manager(monkeypatch, pump_off_loop=True)
    try:
        with patch.object(subagent_mod, "check_memory_available", short_above_the_line):
            await AGENT_BUDGET.fresh_reading()
            assert not AGENT_BUDGET.below_danger_line()
            with patch.object(SubagentManager, "_run", new=AsyncMock()):
                info = mgr.spawn("not held", parent_session_key=_PARENT)
        assert info.queued is False
    finally:
        _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
@pytest.mark.parametrize("low", [False, True])
async def test_a_spawn_with_no_reading_yet_is_judged_on_one_taken_on_a_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reading_lands: None, low: bool
) -> None:
    """The first spawn, or the first in over a minute: the gate stops, the host is read on
    a worker, and the re-entry lifts the floor only above main's danger line."""
    import threading

    from kiro_crew.agent_budget import AGENT_BUDGET

    home = tmp_path / "bare-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(json.dumps({"agent": {}}), encoding="utf-8")
    _invalidate_config_cache()
    threads: list[int] = []

    def measured() -> tuple[int, int, bool]:
        threads.append(threading.get_ident())
        return 100, 50, low

    monkeypatch.setattr(AGENT_BUDGET, "_measure", measured)
    monkeypatch.setattr(subagent_mod, "check_memory_available", lambda *_a, **_k: (False, 2.5))
    mgr = await _manager(monkeypatch, pump_off_loop=True)
    try:
        assert AGENT_BUDGET._limit is None, "fixture: no reading yet"
        with patch.object(SubagentManager, "_run", new=AsyncMock()):
            info = await mgr.spawn_async("first", parent_session_key=_PARENT)
        assert info is not None and info.queued is low
        assert threads and threading.get_ident() not in threads
    finally:
        _close(mgr)


# ── queue depth reconcile ─────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_stop_of_a_deferred_row_republishes_the_depth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two spawns the floor defers are counted; stopping one re-counts to 1, then 0."""
    mgr = await _manager(monkeypatch, pump_off_loop=True)
    try:
        rows = _defer(mgr, 2)
        await _settle(mgr)
        assert mgr.published_queued_depths() == {_PARENT: 2}
        events = _record(mgr)

        assert await mgr.cancel(rows[0].id) is True
        await _settle(mgr)
        assert [frame["queued"] for frame in _depths(events)] == [1]
        assert _store_waiting(mgr) == 1

        assert await mgr.cancel_for_parent(_PARENT) == (0, 1)
        await _settle(mgr)
        assert _card(events) == 0 and _store_waiting(mgr) == 0
    finally:
        _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_deferred_row_starts_when_memory_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The floor holds the row, and the pump releases it once the host clears the floor."""
    mgr = await _manager(monkeypatch, pump_off_loop=True)
    try:
        (row,) = _defer(mgr, 1)
        await _settle(mgr)
        assert mgr._taskq.state_of(row.id) == model.QUEUED
        assert row.id not in mgr._agents

        later = mgr._taskq.now() + 3600
        mgr._taskq._clock = lambda: later
        monkeypatch.setattr(
            subagent_mod,
            "check_memory_available",
            lambda min_gb=None, path=None: (True, _STORED_FLOOR_GB + 20.0),
        )
        with patch.object(SubagentManager, "_run", new=AsyncMock()):
            mgr._drain_queue()
            await _settle(mgr)
        assert mgr._taskq.state_of(row.id) == model.STARTING
        assert row.id in mgr._agents
    finally:
        _close(mgr)


# ── release queued ────────────────────────────────────────────────────────────

env = _member_env


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_the_parent_releases_its_own_deferred_spawn(env, monkeypatch) -> None:
    """The floor defers the spawn; the parent's release cancels the row and it never starts."""
    _store_floor(env.home)  # the ``env`` fixture moves the data home after the autouse one
    mgr, started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await mgr.spawn_async("summarize the log", parent_session_key=PARENT)
        assert info is not None and info.queued is True
        assert mgr.get(info.id) is None, "fixture: a deferred row has no registered run"

        other = await messaging.api_spawn_release(_release(env, info.id, "dashboard:bob"))
        assert other.status == 404
        assert await mgr.queued_run_async(info.id) is not None

        resp = await messaging.api_spawn_release(_release(env, info.id, PARENT))
        assert resp.status == 200, resp.text
        assert json.loads(resp.text) == {"conversation": info.id, "status": "cancelled"}
        row = await mgr._taskq.run(mgr._taskq.get, info.id)
        assert row is not None and row.state == taskq.CANCELLED
        assert started == []
    finally:
        await _close_released(mgr)


# ── max wait ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_row_the_floor_holds_ends_at_the_max_wait(monkeypatch) -> None:
    """Re-checked while short of the floor, the row keeps waiting inside the bound and
    ends in one delivered terminal at it, with the parent's depth at 0."""
    async with _harness(monkeypatch) as h:
        await _reload_bound(h, 90)
        info = await h.spawn()
        await _recheck(h, 2)
        assert h.queued[-1]["queued"] == 1, h.queued
        h.clock.advance(_ADMIT - 1)
        await h.pump()
        assert h.state(info.id) == taskq.QUEUED and h.delivered == []

        h.clock.advance(1)
        await h.pump(1)
        assert h.state(info.id) == taskq.FAILED
        assert [d.error for d in h.delivered] == [QUEUED_WAIT_EXPIRED_TEXT]
        assert len(_expired_reports(h, info.id)) == 1
        assert h.queued[-1] == {"queued": 0}
        assert not h.started.is_set()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_row_the_floor_holds_starts_when_memory_returns_inside_the_bound(
    monkeypatch,
) -> None:
    async with _harness(monkeypatch) as h:
        await _reload_bound(h, 1800)
        info = await h.spawn()
        await _recheck(h, 1)
        assert h.state(info.id) == taskq.QUEUED

        h.free["gb"] = _STORED_FLOOR_GB + 20.0
        await _recheck(h, 1)
        await await_until(h.started, what="the released row to start")
        assert h.state(info.id) != taskq.QUEUED and h.delivered == []


# ── rechecked entry ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_held_recheck_still_reads_as_pending_on_the_stored_floor(monkeypatch) -> None:
    """The spawn is deferred by the floor, popped for its re-check, and counted while held;
    memory then recovers and the held entry starts (the context manager's own exit)."""
    async with held_recheck(monkeypatch) as (mgr, info):
        await _window_depth(mgr, info)
        assert mgr.queued_count_for(RECHECK_PARENT) == 1


# ── task-queue admission ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_memory_pressure_defers_into_the_store_and_the_pump_starts_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored floor above the host's free memory defers into the store, not a refusal;
    once the clock passes and memory clears, the pump takes the row."""
    from test_taskq_admission_integration import _manager as taskq_manager

    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        mgr = await taskq_manager()
        with monkeypatch.context() as pressure:
            pressure.setattr(
                subagent_mod, "check_memory_available", lambda min_gb=None, path=None: (False, 0.5)
            )
            with patch.object(SubagentManager, "_run", new=AsyncMock()):
                info = mgr.spawn("later", parent_session_key="dash:1")
            assert info.queued is True and info.done is False and not info.error
            store = mgr._taskq
            row = store.get(info.id)
            assert row.state == model.QUEUED
            assert row.next_run_at is not None and row.next_run_at > store.now()
            assert [e.kind for e in store.events(info.id)] == ["accepted", "deferred"]
            assert info.id not in mgr._agents and mgr._running_count == 0
            assert mgr.queued_count_for("dash:1") == 1
        later = store.now() + 3600
        store._clock = lambda: later
        with patch.object(SubagentManager, "_run", new=AsyncMock()):
            mgr._drain_queue()
        assert store.state_of(info.id) == model.STARTING
        assert info.id in mgr._agents
