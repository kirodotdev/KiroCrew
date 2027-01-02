"""With the runtime fabric on, an engine over its RSS ceiling empties and ends.

Each case drives the real RSS tick against the real lease table with chats placed on one
fake engine. ``manager.reset`` is a stand-in that gives the chat's lease back, as the
provider's shutdown does, and ends the engine with the last one. Off, a tick recycles one
chat per runtime, as on main.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.runtime_ownership as ro
from kiro_crew import session
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.session_rss_rebound import RSS_SETTLE_SECS, RssFootprint
from kiro_crew.testing.ids import UNALLOCATABLE_PID

CEILING = 1000
PID = UNALLOCATABLE_PID + 5100
NEW_PID = PID + 1
#: A turn that ended this long before a tick leaves the tick reading its memory.
JUST_USED = RSS_SETTLE_SECS / 2

pytestmark = pytest.mark.usefixtures("sessions_hold_their_runtimes")


class _Engine:
    acp_backend = ACP_BACKEND_KAS

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive


class _Host:
    """One gateway: a manager, *chats* idle chats on one engine, a clock and a tree size."""

    def __init__(self, chats: int, *, per_chat_mb: int = 1500) -> None:
        cfg = MagicMock()
        cfg.session.pool_size = cfg.session.pool_ttl_secs = 0
        cfg.session.pool_agent = ""
        cfg.session.watchdog_rss_max_mb = CEILING
        self.manager = session.SessionManager(cfg=cfg, provider_factory=None)
        self.cleanup = self.manager._cleanup_boundary()
        self.clock = 5000.0
        self.close_secs = 0.0
        self.rss = chats * per_chat_mb
        self.engine = _Engine(PID)
        self.leases: dict[str, str] = {}
        self.moved: list[str] = []
        self.jobs: set[str] = set()
        self.relieved: list[str] = []
        self.cleanup._deps = replace(
            self.cleanup._deps,
            monotonic=lambda: self.clock,
            idle_held_keys=lambda: frozenset(self.jobs),
            rss_job_relief=lambda key, *_: key in self.jobs and not self.relieved.append(key),
        )
        self.manager.reset = self._reset  # type: ignore[method-assign]
        self.manager.get_pid = lambda key: PID if key in self.leases else None
        # Read under its ceiling twice, long ago: a later crossing is growth.
        self.cleanup.state.rss_footprints[PID] = RssFootprint(0.0, 100, settled=True)
        self.keys = [f"dashboard:chat-{n}-1" for n in range(chats)]

    async def start(self, *, busy: int = 0) -> None:
        for n, key in enumerate(self.keys):
            acquired = await self.place(key, self.engine)
            assert acquired.runtime is self.engine
            self.leases[key] = acquired.lease
            chat = MagicMock()
            chat.semaphore.locked.return_value = n < busy
            chat.last_used = float("-inf")
            self.manager._sessions[key] = chat

    async def place(self, key: str, engine: _Engine):
        async def spawn() -> _Engine:
            return engine

        acquired = await ro.table().acquire("k", key, spawn, cap=64)
        mark = getattr(ro.table(), "mark_started", None)
        if mark is not None:
            mark(acquired.lease)
        return acquired

    async def _reset(
        self, key: str, *, expect_session, skip_if_busy, skip_if_injecting, refuse_if
    ) -> bool:
        if expect_session.semaphore.locked() or refuse_if():
            return False
        self.clock += self.close_secs
        del self.manager._sessions[key]
        self.moved.append(key)
        if await ro.table().release(self.leases.pop(key)) is not None:
            self.engine.alive = False
        return True

    def busy(self, key: str, running: bool) -> None:
        self.manager._sessions[key].semaphore.locked.return_value = running

    async def look(self, run=None, *, after: float = 60.0) -> None:
        """One tick (or *run*), then the time to the next look passes."""
        with (
            patch.object(session.platform_compat, "IS_WINDOWS", False),
            patch("kiro_crew.session._build_child_map", return_value={}),
            patch("kiro_crew.session._rss_mb_from_tree", side_effect=lambda *_: self.rss),
            patch("kiro_crew.session_cleanup_leftovers.snapshot", AsyncMock(return_value=None)),
        ):
            await (run or self.manager._rss_threshold_check)()
        self.clock += after


@pytest.fixture(autouse=True)
def _table():
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("chats", [1, 4])
async def test_a_reading_that_is_not_judged_still_closes_the_engine(runtime_fabric_on, chats):
    host = _Host(chats)
    await host.start()
    host.manager._sessions[host.keys[0]].last_used = host.clock - JUST_USED
    await host.look()
    assert host.moved == []
    late = await host.place("dashboard:late-1", _Engine(NEW_PID))
    assert late.runtime.pid == NEW_PID


@pytest.mark.asyncio
async def test_an_engine_with_only_busy_chats_is_closed(runtime_fabric_on):
    host = _Host(1)
    await host.start(busy=1)
    await host.look()
    assert host.moved == []
    late = await host.place("dashboard:late-1", _Engine(NEW_PID))
    assert late.runtime.pid == NEW_PID


@pytest.mark.asyncio
async def test_an_engine_under_its_ceiling_stays_open(runtime_fabric_on):
    host = _Host(4, per_chat_mb=CEILING)
    await host.start()
    await host.look()
    late = await host.place("dashboard:late-1", _Engine(NEW_PID))
    assert host.moved == [] and late.runtime is host.engine


@pytest.mark.asyncio
async def test_one_tick_moves_every_idle_chat_and_ends_the_engine(runtime_fabric_on):
    host = _Host(64)
    await host.start()
    await host.look()
    assert host.moved == host.keys
    assert host.engine.alive is False


@pytest.mark.asyncio
async def test_off_one_tick_recycles_one_chat(runtime_fabric_off):
    host = _Host(4)
    await host.start()
    await host.look()
    assert host.moved == host.keys[:1]
    assert host.cleanup.state.rss_over == {}


@pytest.mark.asyncio
async def test_a_chat_in_use_all_the_time_cannot_hold_the_idle_ones(runtime_fabric_on):
    """Its turn always ended seconds ago: the second reading over the ceiling is judged."""
    host = _Host(4)
    await host.start()
    for _ in range(2):
        assert host.moved == []
        host.manager._sessions[host.keys[0]].last_used = host.clock - JUST_USED
        await host.look()
    assert host.moved == host.keys


@pytest.mark.asyncio
async def test_a_reading_under_the_ceiling_starts_the_count_again(runtime_fabric_on):
    host = _Host(4)
    await host.start()
    over = host.rss
    for rss in (over, 100, over):
        host.rss = rss
        host.manager._sessions[host.keys[0]].last_used = host.clock - JUST_USED
        await host.look()
    assert host.moved == []


@pytest.mark.asyncio
async def test_a_chat_alone_on_its_engine_waits_until_it_is_quiet(runtime_fabric_on):
    """As on main: each reading right after one of its own turns is that turn's memory."""
    host = _Host(1)
    await host.start()
    for _ in range(3):
        host.manager._sessions[host.keys[0]].last_used = host.clock - JUST_USED
        await host.look()
    assert host.moved == []
    await host.look()
    assert host.moved == host.keys


@pytest.mark.asyncio
async def test_a_chat_with_a_running_job_keeps_it_while_idle_chats_move(runtime_fabric_on):
    host = _Host(4)
    await host.start()
    host.jobs = {host.keys[0]}
    await host.look()
    # The heap stays as it was and the ceiling is now one chat's: the job still ends first.
    assert host.rss > 2 * CEILING
    for _ in range(3):
        await host.look()
    assert host.moved == host.keys[1:]
    assert host.relieved == [] and host.engine.alive
    host.jobs = set()
    await host.look()
    assert sorted(host.moved) == sorted(host.keys)
    assert host.engine.alive is False


@pytest.mark.asyncio
async def test_a_job_does_not_keep_an_engine_that_grows_past_twice_its_ceiling(runtime_fabric_on):
    host = _Host(4)
    await host.start()
    host.jobs = {host.keys[0]}
    await host.look()
    host.rss = 2 * 4 * CEILING + 1
    await host.look()
    assert host.relieved == [host.keys[0]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ends_as", "said"),
    [("stopped", True), ("outcome_unknown", False), ("completed", False)],
)
async def test_a_job_moved_with_its_chat_is_named_in_the_notice(
    runtime_fabric_on, monkeypatch, ends_as, said
):
    """The engine ends the job as it closes the session, so no other notice names it;
    one that ran when its engine exited has the exit's own."""
    host = _Host(1)
    await host.start()
    key = host.keys[0]
    job = SimpleNamespace(status="running")
    store = SimpleNamespace(
        busy_session_ids=lambda: ["sid", "other"],
        session_key_of=lambda sid: key if sid == "sid" else "dashboard:other-1",
        running=lambda sid: [job],
    )
    monkeypatch.setattr("kiro_crew.agent_sdk.background_tasks.STORE", store)
    reset, told = host.manager.reset, AsyncMock()

    async def closes(key, **kwargs):
        job.status = ends_as
        return await reset(key, **kwargs)

    host.manager.reset = closes  # type: ignore[method-assign]
    host.manager._fire_recycle_callback = told  # type: ignore[method-assign]
    host.rss = 2 * CEILING + 1
    await host.look()
    told.assert_awaited_once()
    assert ("1 running background job(s) stopped" in told.await_args.kwargs["reason"]) is said


@pytest.mark.asyncio
async def test_a_job_of_a_chat_alone_on_its_engine_is_judged_as_on_main(runtime_fabric_on):
    host = _Host(1)
    await host.start()
    host.jobs = {host.keys[0]}
    await host.look()
    assert host.relieved == [host.keys[0]]


@pytest.mark.asyncio
async def test_unreadable_holds_move_one_chat_a_tick(runtime_fabric_on):
    host = _Host(4)
    await host.start()

    def unreadable():
        raise RuntimeError("boom")

    host.cleanup._deps = replace(host.cleanup._deps, idle_held_keys=unreadable)
    await host.look()
    assert host.moved == host.keys[:1]


@pytest.mark.asyncio
async def test_a_slow_pass_stops_and_the_next_look_goes_on(runtime_fabric_on):
    from kiro_crew.session_rss_drain_fabric import DRAIN_PASS_SECS, drain_pass

    host = _Host(8)
    host.close_secs = DRAIN_PASS_SECS / 4
    await host.start()
    await host.look()
    assert host.moved == host.keys[:4]
    await host.look(lambda: drain_pass(host.cleanup))
    assert host.moved == host.keys
    assert host.engine.alive is False


@pytest.mark.asyncio
async def test_64_chats_with_four_in_use_empty_as_soon_as_each_pauses(runtime_fabric_on):
    from kiro_crew.session_rss_drain_fabric import drain_pass

    host = _Host(64)
    await host.start(busy=4)
    await host.look()
    assert sorted(host.moved) == sorted(host.keys[4:])
    # Still mid-turn at each look: left alone, and the engine lives.
    for _ in range(3):
        await host.look(lambda: drain_pass(host.cleanup))
    assert len(host.moved) == 60 and host.engine.alive
    for n, key in enumerate(host.keys[:4]):
        host.busy(key, False)
        host.manager._sessions[key].last_used = host.clock - 1.0
        await host.look(lambda: drain_pass(host.cleanup))
        assert len(host.moved) == 61 + n
    assert host.engine.alive is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "footprint", [RssFootprint(0.0, 100), RssFootprint(0.0, 9000, held_mb=9000, settled=True)]
)
async def test_an_engine_not_being_emptied_gets_no_extra_look(runtime_fabric_on, footprint):
    from kiro_crew.session_rss_drain_fabric import drain_pass

    host = _Host(2)
    await host.start()
    host.cleanup.state.rss_over[PID] = (0.0, 0)
    host.cleanup.state.rss_footprints[PID] = footprint
    host.manager._rss_threshold_check = AsyncMock()  # type: ignore[method-assign]
    host.cleanup._rss_threshold_check = AsyncMock()  # type: ignore[method-assign]
    await drain_pass(host.cleanup)
    host.cleanup._rss_threshold_check.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_ended_engine_gets_no_extra_look(runtime_fabric_on):
    from kiro_crew.session_rss_drain_fabric import drain_pass

    host = _Host(2)
    await host.start()
    await host.look()
    assert host.engine.alive is False
    host.cleanup._rss_threshold_check = AsyncMock()  # type: ignore[method-assign]
    await drain_pass(host.cleanup)
    host.cleanup._rss_threshold_check.assert_not_awaited()
    assert host.cleanup.state.rss_over == {}


@pytest.mark.asyncio
async def test_the_loop_looks_again_at_each_wake_between_two_ticks(fabric_off_and_on):
    """A 300 s interval wakes every 60 s: four extra looks before the tick, none off."""
    host = _Host(2)
    await host.start(busy=2)
    host.cleanup.state.rss_over[PID] = (0.0, 0)
    looks: list[float] = []

    async def look() -> None:
        looks.append(host.clock)

    class _Signal:
        wakes = 0

        def is_set(self) -> bool:
            return self.wakes == 5

        async def wait(self) -> None:
            self.wakes += 1
            raise asyncio.TimeoutError

    signal = _Signal()
    host.cleanup._deps = replace(host.cleanup._deps, get_shutdown_signal=lambda: signal)
    host.cleanup._rss_threshold_check = look  # type: ignore[method-assign]
    host.cleanup._adopt_idle_policy = lambda: 300.0  # type: ignore[method-assign]
    ticked = AsyncMock(side_effect=asyncio.CancelledError)
    host.manager._watchdog = MagicMock(tick=ticked)
    with pytest.raises(asyncio.CancelledError):
        await host.cleanup._run_cleanup_ticks(300.0)
    ticked.assert_awaited_once()
    assert len(looks) == (4 if fabric_off_and_on else 0)
