"""The conductor's worker growth wake must not name a worker the same tick recycled.

``SessionCleanup._rss_threshold_check`` measures every session's tree once per tick,
recycles the idle ones over ``session.watchdog_rss_max_mb``, and then hands the
tick's sizes to the worker growth wake (``resource_pressure.note_watchdog_sizes``).
A worker whose tree first holds 25% of host RAM wakes its conductor with
``worker <item> holds <n> GB (<p>% of RAM)``. On a 16 GiB host the default 4096 MB
ceiling IS 25% of RAM, so the reading that recycles a worker is the one that would
wake the conductor about a process that is already gone.

These tests count the growth wakes the tick records (``worker_growth()`` entries and
conductor pulls) for workers it recycled and for workers it left running.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import session, session_cleanup_leftovers
from kiro_crew.notifications import resource_pressure
from kiro_crew.session_ledger_layout import ledger_key
from kiro_crew.testing.ids import unallocatable_pids

HOST_MIB = 16384  # a 16 GiB machine
CEILING_MB = 4096  # the shipped session.watchdog_rss_max_mb
OVER_MB = 4300  # over the ceiling and 26% of the host


def _make_manager():
    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    cfg.session.watchdog_rss_max_mb = CEILING_MB
    return session.SessionManager(cfg=cfg, provider_factory=None)


def _worker(busy: bool = False):
    sess = MagicMock()
    sess.semaphore = MagicMock()
    sess.semaphore.locked.return_value = busy
    sess.last_used = float("-inf")  # quiet long before the tick
    return sess


@pytest.fixture
def growth_wakes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Fresh growth marks, a 16 GiB host, and a count of conductor pulls."""
    monkeypatch.setattr(session.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(resource_pressure, "_worker_growth", {})
    monkeypatch.setattr(resource_pressure, "_session_marks", {})
    monkeypatch.setattr("kiro_crew.platform_compat.host_total_mib", lambda: HOST_MIB)
    pulls: list[int] = []
    monkeypatch.setattr(resource_pressure, "_pull_watching_conductors", lambda: pulls.append(1))
    return pulls


async def _tick(
    manager,
    sizes: dict[str, int],
    attached: frozenset[str] = frozenset(),
    busy: frozenset[str] = frozenset(),
    on_measure: Callable[[str], None] = lambda _key: None,
) -> list[str]:
    """One RSS tick over workers of *sizes* MB; returns the keys it recycled."""
    pids = dict(zip(sizes, unallocatable_pids(len(sizes))))
    keys = {pid: key for key, pid in pids.items()}
    for key in sizes:
        manager._sessions[key] = _worker(busy=key in busy)
    manager.get_pid = MagicMock(side_effect=lambda key: pids.get(key))
    recycled: list[str] = []

    async def reset(key, **kwargs):
        manager._sessions.pop(key, None)
        recycled.append(key)
        return True

    def measure(pid, _children):
        on_measure(keys[pid])
        return sizes[keys[pid]]

    manager.reset = AsyncMock(side_effect=reset)
    manager.set_subagent_probe(lambda key: key in attached)
    with (
        patch("kiro_crew.session._build_child_map", return_value={}),
        patch("kiro_crew.session._rss_mb_from_tree", side_effect=measure),
    ):
        await manager._rss_threshold_check()
    return recycled


def _woke() -> list[str]:
    return sorted(resource_pressure.worker_growth())


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling", "sessions_hold_their_runtimes")
@pytest.mark.asyncio
async def test_a_recycled_worker_wakes_no_conductor(growth_wakes) -> None:
    recycled = await _tick(_make_manager(), {"dashboard:worker-1": OVER_MB})

    assert recycled == ["dashboard:worker-1"]
    assert _woke() == [] and growth_wakes == [], (
        f"the tick recycled {recycled} and still recorded growth wakes for {_woke()}: "
        "'holds 4.2 GB (26% of RAM)' about a process it had just ended"
    )


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling", "sessions_hold_their_runtimes")
@pytest.mark.asyncio
async def test_five_workers_wake_only_for_the_one_still_holding_memory(growth_wakes) -> None:
    """Two recycled, one kept for its sub-agent work, two small: one wake, for the kept one."""
    sizes = {f"dashboard:worker-{n}": OVER_MB if n < 3 else 1000 for n in range(5)}

    recycled = await _tick(_make_manager(), sizes, attached=frozenset({"dashboard:worker-2"}))

    assert sorted(recycled) == ["dashboard:worker-0", "dashboard:worker-1"]
    assert _woke() == [ledger_key("dashboard:worker-2")]
    assert len(growth_wakes) == 1


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling", "sessions_hold_their_runtimes")
@pytest.mark.asyncio
@pytest.mark.parametrize("kept_by", ["sub-agent work", "a running turn"])
async def test_a_worker_left_running_over_the_share_still_wakes(growth_wakes, kept_by) -> None:
    """The wake is unchanged for a worker that keeps its memory, idle or busy."""
    key = "dashboard:worker-1"
    kept = frozenset({key})
    attached, busy = (kept, frozenset()) if kept_by == "sub-agent work" else (frozenset(), kept)

    recycled = await _tick(_make_manager(), {key: OVER_MB}, attached=attached, busy=busy)

    assert recycled == []
    assert _woke() == [ledger_key(key)]
    assert len(growth_wakes) == 1


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling", "sessions_hold_their_runtimes")
@pytest.mark.asyncio
async def test_workers_under_the_share_wake_nobody(growth_wakes) -> None:
    await _tick(_make_manager(), {"dashboard:worker-1": 1000, "dashboard:worker-2": 1000})

    assert _woke() == [] and growth_wakes == []


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling", "sessions_hold_their_runtimes")
@pytest.mark.asyncio
async def test_a_session_replaced_during_the_tick_is_not_named_with_the_old_size(
    growth_wakes,
) -> None:
    """The key changed hands while the tick measured: the size belongs to the old process."""
    key = "dashboard:worker-1"
    manager = _make_manager()

    def replace(measured: str) -> None:
        manager._sessions[measured] = _worker()

    recycled = await _tick(manager, {key: OVER_MB}, attached=frozenset({key}), on_measure=replace)

    assert recycled == []
    assert _woke() == [] and growth_wakes == []


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling")
@pytest.mark.asyncio
async def test_one_unreadable_identity_does_not_wake_twice_for_the_same_memory(
    growth_wakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tick that could not tell whose the process is measured nothing, so nothing grew."""
    key = "dashboard:worker-1"
    manager = _make_manager()
    monkeypatch.setattr(session.platform_compat, "pid_exists", lambda pid: True)
    monkeypatch.setattr(session.platform_compat, "get_process_start_id", lambda pid: "test-host")
    for own in (True, None, True):
        monkeypatch.setattr(
            session_cleanup_leftovers, "holds_own_runtime", lambda pid, session, own=own: own
        )
        await _tick(manager, {key: OVER_MB}, busy=frozenset({key}))
        assert _woke() == [ledger_key(key)]
    assert len(growth_wakes) == 1


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling")
@pytest.mark.parametrize("left_mb", [0, OVER_MB], ids=["nothing-left", "a-job-holds-memory"])
@pytest.mark.asyncio
async def test_a_gone_runtime_rearms_the_replacement_workers_share_wake(
    growth_wakes, monkeypatch: pytest.MonkeyPatch, left_mb: int
) -> None:
    key = "dashboard:worker-1"
    pid = unallocatable_pids(1)[0]
    manager = _make_manager()
    sess = _worker(busy=True)
    manager._sessions[key] = sess
    manager.get_pid = MagicMock(return_value=pid)
    manager.reset = AsyncMock()
    live: str | None = "first-runtime"
    size = OVER_MB
    monkeypatch.setattr(
        session.platform_compat,
        "get_process_start_id",
        lambda pid: "test-host" if pid == os.getpid() else live,
    )
    monkeypatch.setattr(session.platform_compat, "pid_exists", lambda pid: live is not None)
    monkeypatch.setattr(session, "_build_child_map", lambda **kw: {})
    measure = MagicMock(side_effect=lambda pid, children: size)
    monkeypatch.setattr(session, "_rss_mb_from_tree", measure)
    monkeypatch.setattr(session_cleanup_leftovers, "snapshot", AsyncMock(return_value=None))

    for live, size, wakes in (
        ("first-runtime", OVER_MB, 1),
        ("first-runtime", OVER_MB, 1),
        (None, left_mb, 1),
        ("replacement-runtime", OVER_MB, 2),
    ):
        if live is not None:
            sess.provider.client._start_time = live
        await manager._rss_threshold_check()
        assert len(growth_wakes) == wakes
        assert _woke() == [ledger_key(key)]
    assert measure.call_count == 4
    manager.reset.assert_not_awaited()
