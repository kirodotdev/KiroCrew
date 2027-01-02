"""The memory recycles act only on a session's own runtime.

A client keeps its runtime's pid after the runtime exits, so the number can name a
process Crew never started. Each recycle compares the live start identity with the one
the client recorded at spawn, and leaves the session alone when they differ or either
is unknown on a live process: nothing is reset or ended, and measurement skips a live
unreadable process unless the host cannot read any process.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import session
from kiro_crew import session_cleanup_leftovers as leftovers_mod
from kiro_crew import session_pid
from kiro_crew import session_pressure_recycle as pressure
from kiro_crew.session_pid_rss import Leftover, SessionLeftovers
from kiro_crew.session_rss_rebound import RssFootprint
from kiro_crew.testing.ids import unallocatable_pids

KEY = "dashboard:x"
PID = unallocatable_pids(1)[0]
OURS = "ours"
STRANGER = "stranger"

#: (recorded at spawn, read now) pairs that do not prove the runtime is the session's.
UNPROVEN = [
    pytest.param(OURS, STRANGER, id="reused"),
    pytest.param(OURS, None, id="live-unreadable"),
    pytest.param(None, STRANGER, id="never-recorded"),
    pytest.param(None, None, id="both-unknown"),
]


class _Host:
    """What the tick reads and ends on a host where *live* holds the pid."""

    def __init__(self, live: str | None) -> None:
        self.live = live
        self.exists = True
        self.rss_mb = 2048
        self.measured: list[int] = []
        #: Who holds the number once a reading is taken, when that changes.
        self.live_after_reading: str | None = None
        self.end = MagicMock(return_value=1)

    def measure(self, pid: int, _children: Any) -> int:
        self.measured.append(pid)
        if self.live_after_reading is not None:
            self.live = self.live_after_reading
        return self.rss_mb

    def leftovers(self, _pid: int) -> SessionLeftovers:
        return SessionLeftovers(self.live or "", [Leftover(5000, "s5000", 1800, "python3")])


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    host = _Host(OURS)
    compat = session_pid.platform_compat
    monkeypatch.setattr(compat, "IS_WINDOWS", False)
    monkeypatch.setattr(
        compat, "get_process_start_id", lambda pid: "test-host" if pid == os.getpid() else host.live
    )
    monkeypatch.setattr(compat, "pid_exists", lambda pid: host.exists)
    monkeypatch.setattr(session, "_build_child_map", lambda **_kw: {})
    monkeypatch.setattr(session, "_rss_mb_from_tree", host.measure)
    monkeypatch.setattr(session_pid, "find_session_leftovers", host.leftovers)
    monkeypatch.setattr(session_pid, "end_session_leftovers", host.end)
    monkeypatch.setattr(leftovers_mod, "can_end_leftovers", lambda: True)
    return host


def _session(recorded: str | None, *, busy: bool = False) -> MagicMock:
    sess = MagicMock()
    sess.semaphore.locked.return_value = busy
    sess.last_used = float("-inf")  # quiet long before the tick
    sess.provider.client._pid = PID
    sess.provider.client._start_time = recorded
    sess.provider.shutdown = AsyncMock()
    return sess


def _manager(sess: MagicMock) -> session.SessionManager:
    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    cfg.session.watchdog_rss_max_mb = 1000
    cfg.session.watchdog_end_leftovers_mid_turn = True
    manager = session.SessionManager(cfg=cfg, provider_factory=None)
    manager._sessions[KEY] = sess
    return manager


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling")
class TestRssTick:
    @pytest.mark.asyncio
    async def test_a_gone_pid_is_measured_without_resetting_or_ending(self, host: _Host) -> None:
        host.live, host.exists, host.rss_mb = None, False, 0
        manager = _manager(_session(OURS))
        manager.reset = AsyncMock(return_value=True)

        await manager._rss_threshold_check()

        assert host.measured == [PID]
        manager.reset.assert_not_awaited()
        host.end.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unreadable_host_still_measures_and_warns_once(
        self, host: _Host, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        host.live = None
        monkeypatch.setattr(session_pid.platform_compat, "get_process_start_id", lambda pid: None)
        monkeypatch.setattr(session_pid, "sys", SimpleNamespace(platform="unsupported"))
        monkeypatch.setattr(session_pid, "_rss_ceiling_inert_warned", False)
        measure = MagicMock(wraps=session_pid._rss_mb_from_tree)
        monkeypatch.setattr(session, "_rss_mb_from_tree", measure)
        manager = _manager(_session(OURS))
        manager.reset = AsyncMock(return_value=True)

        await manager._rss_threshold_check()
        await manager._rss_threshold_check()

        assert measure.call_count == 2
        measure.assert_called_with(PID, {})
        warned = [
            record
            for record in caplog.records
            if record.name == session_pid.logger.name
            and "session RSS ceiling cannot measure" in record.getMessage()
        ]
        assert len(warned) == 1
        manager.reset.assert_not_awaited()
        host.end.assert_not_called()

    @pytest.mark.asyncio
    async def test_its_own_runtime_is_recycled_and_its_leftovers_ended(self, host: _Host) -> None:
        manager = _manager(_session(OURS))
        manager.reset = AsyncMock(return_value=True)
        await manager._rss_threshold_check()
        assert host.measured == [PID]
        manager.reset.assert_awaited_once()
        host.end.assert_called_once()

    @pytest.mark.parametrize("busy", [False, True], ids=["idle", "mid-turn"])
    @pytest.mark.parametrize(("recorded", "live"), UNPROVEN)
    @pytest.mark.asyncio
    async def test_an_unproven_runtime_is_not_measured_reset_or_ended(
        self, host: _Host, recorded: str | None, live: str | None, busy: bool
    ) -> None:
        host.live = live
        manager = _manager(_session(recorded, busy=busy))
        manager.reset = AsyncMock(return_value=True)
        await manager._rss_threshold_check()
        assert host.measured == []
        manager.reset.assert_not_awaited()
        host.end.assert_not_called()

    @pytest.mark.parametrize("busy", [False, True], ids=["idle", "mid-turn"])
    @pytest.mark.asyncio
    async def test_a_number_reused_during_the_reading_drops_the_reading(
        self, host: _Host, monkeypatch: pytest.MonkeyPatch, busy: bool
    ) -> None:
        """The size is another process's, so no rule judges it and no one is told of it."""
        host.live_after_reading = STRANGER
        published: list[dict[int, int]] = []
        monkeypatch.setattr(
            "kiro_crew.session_cleanup_spare.note_tick_sizes",
            lambda sessions, rss_by_pid, live: published.append(dict(rss_by_pid)),
        )
        judged = MagicMock(return_value=None)
        monkeypatch.setattr("kiro_crew.session_cleanup.judge_rss_reading", judged)
        manager = _manager(_session(OURS, busy=busy))
        manager.reset = AsyncMock(return_value=True)
        await manager._rss_threshold_check()
        assert host.measured == [PID]
        judged.assert_not_called()
        assert published == [{}]
        host.end.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_cached_reading_is_not_lent_to_the_numbers_new_owner(self, host: _Host) -> None:
        """An idle co-tenant was measured; the number changed hands before the busy one's turn."""
        cleanup = _manager(_session(OURS))._cleanup_boundary()
        loop = asyncio.get_running_loop()
        cache: dict[int, int] = {}

        async def read(sess: MagicMock) -> int | None:
            return await leftovers_mod.own_tree_mb(
                cleanup, PID, sess, lambda pid: host.measure(pid, None), cache, loop
            )

        assert await read(_session(OURS)) == 2048
        assert await read(_session(OURS)) == 2048
        host.live = STRANGER
        assert await read(_session(OURS)) is None
        assert host.measured == [PID]

    @pytest.mark.parametrize(
        ("live", "kept"),
        [pytest.param(None, True, id="unreadable"), pytest.param(STRANGER, False, id="reused")],
    )
    @pytest.mark.asyncio
    async def test_a_footprint_outlives_one_unreadable_identity(
        self, host: _Host, live: str | None, kept: bool
    ) -> None:
        manager = _manager(_session(OURS))
        manager.reset = AsyncMock(return_value=True)
        footprints = manager._cleanup_boundary().state.rss_footprints
        footprints[PID] = RssFootprint(seen_at=0.0, settled=True)
        host.live = live
        await manager._rss_threshold_check()
        assert host.measured == []
        assert (PID in footprints) is kept

    @pytest.mark.asyncio
    async def test_a_new_process_on_a_reused_number_starts_its_own_size_history(
        self, host: _Host
    ) -> None:
        """Another chat's process had this number and was read under the ceiling."""
        manager = _manager(_session(OURS))
        manager.reset = AsyncMock(return_value=True)
        footprints = manager._cleanup_boundary().state.rss_footprints
        footprints[PID] = RssFootprint(seen_at=0.0, settled=True, start_id="an earlier process")

        await manager._rss_threshold_check()

        manager.reset.assert_not_awaited()
        first = footprints[PID]
        assert (first.seen_mb, first.settled, first.start_id) == (2048, False, OURS)

    @pytest.mark.asyncio
    async def test_a_turns_notice_is_not_rearmed_by_one_unreadable_identity(
        self, host: _Host
    ) -> None:
        manager = _manager(_session(OURS, busy=True))
        notices: list[str] = []
        manager.on_leftover_memory = lambda key, text: notices.append(key)
        for host.live in (OURS, None, OURS):
            await manager._rss_threshold_check()
        assert notices == [KEY]

    @pytest.mark.asyncio
    async def test_a_number_reused_after_the_reading_stops_the_recycle(self, host: _Host) -> None:
        manager = _manager(_session(OURS))
        manager.reset = AsyncMock(return_value=True)
        relief = MagicMock(return_value=False)
        manager.set_rss_job_relief(relief)

        async def probe(_key: str) -> bool:
            host.live = STRANGER
            return False

        manager.set_subagent_probe(probe)
        await manager._rss_threshold_check()
        assert host.measured == [PID]
        relief.assert_not_called()
        manager.reset.assert_not_awaited()
        host.end.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_number_reused_while_reset_waits_for_its_lock_keeps_the_session(
        self, host: _Host
    ) -> None:
        sess = _session(OURS)
        manager = _manager(sess)
        reset = manager.reset

        async def reset_after_reuse(*args: Any, **kwargs: Any) -> bool:
            host.live = STRANGER
            return await reset(*args, **kwargs)

        manager.reset = reset_after_reuse
        await manager._rss_threshold_check()
        assert manager._sessions == {KEY: sess}
        sess.provider.shutdown.assert_not_awaited()
        host.end.assert_not_called()

    @pytest.mark.asyncio
    async def test_leftovers_read_from_another_process_are_dropped(self, host: _Host) -> None:
        cleanup = _manager(_session(OURS))._cleanup_boundary()
        loop = asyncio.get_running_loop()
        assert await leftovers_mod.snapshot(cleanup, PID, _session(OURS), loop) is not None
        host.live = STRANGER
        assert await leftovers_mod.snapshot(cleanup, PID, _session(OURS), loop) is None
        assert await leftovers_mod.snapshot(cleanup, PID, _session(None), loop) is None


def _pressure_rows(*sessions: tuple[str, MagicMock]) -> list[pressure.Tenant]:
    cleanup = SimpleNamespace(
        _deps=SimpleNamespace(get_persistent_keys=frozenset, get_channel_prefix=lambda: "channel:"),
        _idle_exempt_keys=frozenset,
        _harness_background_launch=lambda _session: None,
        _injection_pending=lambda _key: False,
        session_runtime_pids=lambda: [(key, PID, sess) for key, sess in sessions],
    )
    settings = pressure.Settings(enabled=True, hold_secs=0, min_idle_secs=0, stop_psi=5.0)
    return pressure._gathered(SimpleNamespace(_cfg=None), cleanup, settings, now=0.0)


@pytest.mark.parametrize(("recorded", "live"), UNPROVEN)
def test_the_pressure_recycle_never_picks_a_session_on_an_unproven_runtime(
    host: _Host, recorded: str | None, live: str | None
) -> None:
    host.live = live
    assert pressure.attempt_order(_pressure_rows((KEY, _session(recorded)))) == []


def test_the_pressure_recycle_picks_the_chat_that_now_has_a_reused_number(host: _Host) -> None:
    """A chat whose runtime exited is no tenant of the runtime that got its number."""
    rows = _pressure_rows(("dashboard:old", _session("gone")), (KEY, _session(OURS)))
    assert [tenant.key for tenant, _group in pressure.attempt_order(rows)] == [KEY]


def test_an_unknown_identity_still_protects_a_shared_runtime(host: _Host) -> None:
    """It may be a real co-tenant, so the runtime is left alone."""
    rows = _pressure_rows(("dashboard:old", _session(None)), (KEY, _session(OURS)))
    assert pressure.attempt_order(rows) == []
