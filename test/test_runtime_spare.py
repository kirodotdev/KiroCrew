"""Warm spare shared KAS processes wait for the next chats, then die when idle.

The last chat leaving a shared KAS process keeps it (signed in, started) as a
spare, up to one per process a burst spreads over (``spread_processes``) and at least
``LEAST_SPARES``: the next chats with the same key join them at once instead of waiting
for a start. With nobody on it for ``SPARE_IDLE_SECS`` it is killed, so cold idle
reaches no agent process, and a gateway shutdown kills it and keeps no new one.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest
from runtime_fabric_fakes import runtime_spawner

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import runtime_spare
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished


class _Runtime:
    acp_backend = ACP_BACKEND_KAS

    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset
        self.killed = asyncio.Event()

    def is_alive(self) -> bool:
        return not self.killed.is_set()

    async def kill(self, *, expected: bool, reason: str) -> None:
        self.killed.set()


pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _table(runtime_fabric_on):
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


async def _place(key: str, session_key: str, spawn, cap: int = 16) -> ro.Acquisition:
    return await ro.table().acquire(key, session_key, spawn, cap=cap)


@pytest.mark.asyncio
async def test_the_last_chat_out_leaves_a_spare_the_next_chat_joins():
    spawn = runtime_spawner(_Runtime)
    first = await _place("k", "dashboard:chat-1-1", spawn)
    assert await ro.table().release(first.lease, keep_spare=True) is None
    assert first.runtime.is_alive()
    second = await _place("k", "dashboard:chat-2-1", spawn)
    assert second.runtime is first.runtime and second.joined
    assert runtime_spare._spares(ro.table()) == []


@pytest.mark.asyncio
async def test_a_restarted_bot_does_not_come_back_to_the_spare_it_was_on():
    """The owner's restart of a Bot whose session ended, on the engine the last chat then left."""
    spawn = runtime_spawner(_Runtime)
    bot = await _place("k", "dashboard:chat-1-1", spawn)
    other = await _place("k", "dashboard:chat-2-1", spawn)
    assert other.runtime is bot.runtime
    for lease in (bot.lease, other.lease):
        await ro.table().release(lease, keep_spare=True)
    assert ro.close_shared_chat_runtime(None, "dashboard:chat-1-1") is bot.runtime
    back = await _place("k", "dashboard:chat-1-1", spawn)
    assert back.runtime is not bot.runtime and not back.joined


@pytest.mark.asyncio
async def test_an_idle_spare_is_killed(monkeypatch):
    monkeypatch.setattr(runtime_spare, "SPARE_IDLE_SECS", 0.0)
    acq = await _place("k", "dashboard:chat-1-1", runtime_spawner(_Runtime))
    await ro.table().release(acq.lease, keep_spare=True)
    await finished(acq.runtime.killed.wait(), "acq.runtime.killed.wait()")
    assert ro.table()._entries == []


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [True, False])
@pytest.mark.parametrize(("burst", "kept"), [(2, 3), (3, 3), (4, 4)])
async def test_spares_up_to_the_burst_width_are_kept_and_a_plain_release_keeps_none(
    monkeypatch, person, burst, kept
):
    """A burst on a small computer spreads over two, and three are kept there."""
    monkeypatch.setattr(rof, "spread_processes", lambda: burst)
    ro.table().person_chats = lambda _key: person
    spawn = runtime_spawner(_Runtime)
    plain = await _place("k0", "dashboard:chat-0-1", spawn)
    first, *rest = [
        await _place(f"k{n}", f"dashboard:chat-{n}-1", spawn) for n in range(1, kept + 2)
    ]
    for acq in (first, *rest):
        assert await ro.table().release(acq.lease, keep_spare=True) is None
    await finished(first.runtime.killed.wait(), "the end of the spare empty the longest")
    assert await ro.table().release(plain.lease) is plain.runtime
    spares = [e.runtime for e in runtime_spare._spares(ro.table())]
    assert spares == [acq.runtime for acq in rest] and len(spares) == kept


@pytest.mark.asyncio
async def test_background_work_never_takes_the_place_of_a_persons_spare(monkeypatch):
    """In whatever order they end: a person waits for the start of their next chat."""
    monkeypatch.setattr(rof, "spread_processes", lambda: 3)
    spawn = runtime_spawner(_Runtime)
    people, work = {"chat-1", "chat-2", "chat-3"}, {"worker-1", "worker-2"}
    for order in itertools.permutations(sorted(people | work)):
        ro._reset_for_tests()
        table = ro.table()
        table.person_chats = people.__contains__
        placed = [await _place(f"k-{who}", who, spawn) for who in order]
        for acq in placed:
            await table.release(acq.lease, keep_spare=True)
        assert {e.key for e in runtime_spare._spares(table)} == {
            f"k-{who}" for who in people
        }, order
        await runtime_spare.kill_spares(table)


@pytest.mark.asyncio
async def test_a_burst_after_a_burst_joins_the_spares_it_left(monkeypatch):
    monkeypatch.setattr(rof, "spread_processes", lambda: 3)
    spawn = runtime_spawner(_Runtime)
    first = [await _place("k", f"dashboard:chat-{i}-1", spawn, cap=1) for i in range(3)]
    assert len({a.runtime for a in first}) == 3
    for acq in first:
        assert await ro.table().release(acq.lease, keep_spare=True) is None
    again = [await _place("k", f"dashboard:chat-{i}-2", spawn, cap=1) for i in range(3, 6)]
    assert {a.runtime for a in again} == {a.runtime for a in first}
    assert all(a.joined for a in again)


@pytest.mark.asyncio
async def test_shutdown_kills_the_spare_and_keeps_no_new_one():
    spawn = runtime_spawner(_Runtime)
    a = await _place("k1", "dashboard:chat-1-1", spawn)
    b = await _place("k2", "dashboard:chat-2-1", spawn)
    await ro.table().release(a.lease, keep_spare=True)
    await runtime_spare.kill_spares(ro.table())
    assert a.runtime.killed.is_set()
    assert await ro.table().release(b.lease, keep_spare=True) is b.runtime


@pytest.mark.asyncio
async def test_a_shutdown_cut_at_the_spares_has_recorded_its_sessions(monkeypatch):
    """The caller of ``close_all`` leaves it at a deadline, and a spare can take seconds
    to die: the session map and the session-end records are written before it."""
    from compaction_stop_declined_helpers import _setup

    from kiro_crew import session_lifecycle

    mgr, key, *_ = await _setup()
    order: list[str] = []
    real_aclose = mgr._session_map.aclose

    async def aclose() -> None:
        order.append("map")
        await real_aclose()

    async def ended(sessions, **_kwargs) -> None:
        assert key in sessions
        order.append("ended")

    async def spares(_table) -> None:
        order.append("spares")
        raise asyncio.CancelledError

    with monkeypatch.context() as m:
        m.setattr(mgr._session_map, "aclose", aclose)
        m.setattr(session_lifecycle, "record_sessions_ended", ended)
        m.setattr(runtime_spare, "kill_spares", spares)
        with pytest.raises(asyncio.CancelledError):
            await mgr.close_all()
    assert order == ["map", "ended", "spares"]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_shutdown_waits_for_a_spare_whose_timer_already_fired():
    """The timer took the entry out of the table, so only its kill task names it."""
    acq = await _place("k", "dashboard:chat-1-1", runtime_spawner(_Runtime))
    await ro.table().release(acq.lease, keep_spare=True)
    dying, let_die = asyncio.Event(), asyncio.Event()

    async def slow_kill(*, expected: bool, reason: str) -> None:
        dying.set()
        await let_die.wait()
        acq.runtime.killed.set()

    acq.runtime.kill = slow_kill
    [entry] = runtime_spare._spares(ro.table())
    entry.spare_timer.cancel()
    runtime_spare._expire(ro.table(), entry)
    await finished(dying.wait(), "the timer's kill")
    closing = asyncio.ensure_future(runtime_spare.kill_spares(ro.table()))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not closing.done()
    let_die.set()
    await finished(closing, "the shutdown")
    assert acq.runtime.killed.is_set()


@pytest.mark.asyncio
async def test_shutdown_kills_every_spare_at_once(monkeypatch):
    monkeypatch.setattr(rof, "spread_processes", lambda: 3)
    spawn = runtime_spawner(_Runtime)
    placed = [await _place(f"k{n}", f"dashboard:chat-{n}-1", spawn) for n in range(3)]
    asked: list[int] = []
    all_asked = asyncio.Event()

    def kill_of(runtime):
        async def kill(*, expected: bool, reason: str) -> None:
            asked.append(runtime.pid)
            if len(asked) == 3:
                all_asked.set()
            await all_asked.wait()  # none ends until all were asked
            runtime.killed.set()

        return kill

    for acq in placed:
        acq.runtime.kill = kill_of(acq.runtime)
        await ro.table().release(acq.lease, keep_spare=True)
    await finished(runtime_spare.kill_spares(ro.table()), "the shutdown")
    assert all(acq.runtime.killed.is_set() for acq in placed)


@pytest.mark.asyncio
async def test_an_engine_past_its_age_is_no_spare():
    """Placement puts no chat on it, so kept it would only hold memory and a spare's place."""
    acq = await _place("k", "dashboard:chat-1-1", runtime_spawner(_Runtime))
    acq.runtime._stale_by_age = lambda: True
    assert await ro.table().release(acq.lease, keep_spare=True) is acq.runtime
    assert ro.table()._entries == []
