"""Where a session goes when it comes back to the shared engines, and what counts as starting.

Pins runtime-ownership.md: a returning session goes back to its last engine only under
that engine's start burst; a background task's lease takes none of the burst; and a
session whose ``session/close`` went unconfirmed goes back to the engine still holding it.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import cpu_lane
from kiro_crew.acp import abandoned_load_fabric
from kiro_crew.acp.session_provider_shared import close_after_unconfirmed_close
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.providers.chat_share_fabric import ChatSharePlacement
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    aged = False

    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset
        self.alive = True
        self._unconfirmed_teardowns: set[str] = set()

    def is_alive(self) -> bool:
        return self.alive

    def _stale_by_age(self) -> bool:
        return self.aged


@pytest.fixture
def table():
    ro._reset_for_tests()
    yield ro.table()
    ro._reset_for_tests()


@pytest.fixture
def spawn():
    counter = itertools.count(1)

    async def spawn():
        return _Runtime(next(counter))

    return spawn


def _key(i: int | str) -> str:
    return f"dashboard:chat-{i}-1"


async def _settled(table, spawn, keys, *, pool="k"):
    """Each of *keys* started, one after another, so all of them share one engine."""
    placed = []
    for key in keys:
        got = await table.acquire(pool, key, spawn, cap=64)
        table.mark_started(got.lease)
        placed.append(got)
    return placed


async def _leave(table, placed, *, unconfirmed: bool):
    """Each lease goes back as ``shutdown_shared`` gives it, its close confirmed or not."""
    for got in placed:
        if unconfirmed:
            key = table._by_lease[got.lease].leases[got.lease]
            got.runtime._unconfirmed_teardowns.add(f"sid-{key}")
            close_after_unconfirmed_close(got.runtime, key, f"sid-{key}")
        await table.release(got.lease, keep_spare=True)


def test_ten_returning_sessions_put_at_most_a_start_burst_on_their_engine(table, spawn):
    async def scenario():
        keys = [_key(i) for i in range(10)]
        anchor, *left = await _settled(table, spawn, [_key("anchor"), *keys])
        await _leave(table, left, unconfirmed=False)
        back = await asyncio.gather(*(table.acquire("k", key, spawn, cap=64) for key in keys))
        return anchor.runtime, back

    engine, back = asyncio.run(scenario())
    assert sum(got.runtime is engine for got in back) == rof.START_BURST


def test_a_session_returning_under_the_burst_takes_its_own_engine_again(table, spawn):
    async def scenario():
        first = await _settled(table, spawn, [_key("a")])
        table.close_to_joins(first[0].runtime.pid)
        second = await _settled(table, spawn, [_key("b"), _key("c")])
        [entry] = [e for e in table._entries if e.runtime is first[0].runtime]
        entry.closed = False  # two open engines; first-fit would pick the older
        await _leave(table, second[1:], unconfirmed=False)
        return second[0].runtime, await table.acquire("k", _key("c"), spawn, cap=64)

    engine, back = asyncio.run(scenario())
    assert back.runtime is engine


@pytest.mark.parametrize("live", [True, False])
def test_a_chat_told_to_leave_its_shared_engine_starts_on_another(table, spawn, live):
    """The owner's restart of a Bot (``close_shared_chat_runtime``): with a live engine, or
    with none and the engine it was on last still held by others."""

    async def scenario():
        bot, worker = await _settled(table, spawn, [_key("bot"), _key("worker")])
        provider = SimpleNamespace(_shared_runtime=True, _runtime=bot.runtime) if live else None
        if not live:
            await _leave(table, [bot], unconfirmed=False)
        left = ro.close_shared_chat_runtime(provider, _key("bot"))
        if live:
            await _leave(table, [bot], unconfirmed=False)
        return worker.runtime, left, await table.acquire("k", _key("bot"), spawn, cap=64)

    engine, left, back = asyncio.run(scenario())
    assert left is engine and engine.is_alive()
    assert not back.joined and back.runtime is not engine
    assert table.leases_on_pid(engine.pid) == 1, "the worker keeps its engine"


def test_a_chat_no_other_chat_shares_an_engine_with_closes_nothing(table, spawn):
    async def scenario():
        [alone] = await _settled(table, spawn, [_key("alone")])
        left = ro.close_shared_chat_runtime(None, _key("alone"))
        return alone.runtime, left, await table.acquire("k", _key("new"), spawn, cap=64)

    engine, left, late = asyncio.run(scenario())
    assert left is None and late.runtime is engine


def test_background_tasks_take_none_of_an_engines_start_burst(table, spawn):
    """A title or a card session connects no MCP server, so four of them do not make an
    engine look mid-burst, and its cap stays the one its chats were placed at."""

    async def scenario():
        cpu_lane.PERSON_PLACEMENT.set(True)
        owners = [_key(i) for i in range(4)]
        [first, *_rest] = await _settled(table, spawn, owners)
        for owner in owners:
            assert table.join_holder_runtime(owner, f"{owner}#bg", lambda *_a: True) is not None
        [entry] = table._entries
        free, cap = table.join_place_free(), entry.cap
        return first.runtime, free, cap, await table.acquire("k", _key("new"), spawn, cap=64)

    engine, free, cap, late = asyncio.run(scenario())
    assert free is True and cap == 64
    assert late.joined and late.runtime is engine


def test_sessions_with_an_unconfirmed_close_all_go_back_to_their_engine(table, spawn):
    """KAS refuses their prompts from any other engine while the old one may hold them, so
    neither its close to joins, its start burst, its age nor its class sends them on; a
    new chat still cannot join it."""

    async def scenario():
        keys = [_key(i) for i in range(10)]
        anchor, *left = await _settled(table, spawn, [_key("anchor"), *keys])
        await _leave(table, left, unconfirmed=True)
        anchor.runtime.aged = True
        cpu_lane.PERSON_PLACEMENT.set(True)  # the engine was founded for background work
        new = await table.acquire("k", _key("new"), spawn, cap=64)
        back = await asyncio.gather(*(table.acquire("k", key, spawn, cap=64) for key in keys))
        return anchor.runtime, new, back

    engine, new, back = asyncio.run(scenario())
    assert new.runtime is not engine
    assert [got.runtime is engine for got in back] == [True] * 10


@pytest.mark.parametrize("case", ["died", "another_pool_key", "answered_later", "already_there"])
def test_an_unconfirmed_session_places_normally_when_its_engine_cannot_take_it(table, spawn, case):
    async def scenario():
        _anchor, left = await _settled(table, spawn, [_key("anchor"), _key("a")])
        engine = left.runtime
        await _leave(table, [left], unconfirmed=True)
        pool = "k"
        if case == "died":
            engine.alive = False
        elif case == "another_pool_key":
            pool = "k2"
        elif case == "answered_later":  # it came back, and that close was answered
            engine._unconfirmed_teardowns.clear()
        else:  # a second start of one session never shares its process
            first = await table.acquire(pool, _key("a"), spawn, cap=64)
            assert first.runtime is engine
        return engine, await table.acquire(pool, _key("a"), spawn, cap=64)

    engine, back = asyncio.run(scenario())
    assert back.runtime is not engine


@pytest.mark.parametrize("answer", ["confirmed", "unanswered", "raised"])
def test_a_failed_start_whose_close_went_unanswered_goes_back_to_its_engine(table, spawn, answer):
    """The engine may still hold the session, and KAS refuses its prompt anywhere else."""

    async def evict(_session_id: str) -> bool:
        if answer == "raised":
            raise RuntimeError("the engine's stdin is stalled")
        return answer == "confirmed"

    async def scenario():
        _other, mine = await _settled(table, spawn, [_key("other"), _key("a")])
        mine.runtime.acp_backend = ACP_BACKEND_KAS
        mine.runtime.evict_session = evict
        if answer != "confirmed":
            mine.runtime._unconfirmed_teardowns.add("sid-a")
        share = object.__new__(ChatSharePlacement)
        share.session_key, share.joined, share.lease = _key("a"), True, mine.lease
        await share.abandon(mine.runtime, "sid-a")
        return table.goes_back("k", _key("a"), 64)

    assert asyncio.run(scenario()) is (answer != "confirmed")


@pytest.mark.parametrize("answered", [True, False])
def test_a_failed_start_reads_the_answer_of_a_teardown_that_never_raises(table, spawn, answered):
    """``terminate_session`` returns whether or not the host answered: what it left on the
    runtime says which."""

    async def scenario():
        _other, mine = await _settled(table, spawn, [_key("other"), _key("a")])

        async def terminate(session_id: str) -> None:
            if not answered:
                mine.runtime._unconfirmed_teardowns.add(session_id)

        mine.runtime.acp_backend = ACP_BACKEND_CLAUDE
        mine.runtime.terminate_session = terminate
        share = object.__new__(ChatSharePlacement)
        share.session_key, share.joined, share.lease = _key("a"), True, mine.lease
        await share.abandon(mine.runtime, "sid-a")
        return table.goes_back("k", _key("a"), 64), table._entries[0].closed

    assert asyncio.run(scenario()) == (not answered, not answered)


def test_the_last_engine_of_a_departed_session_is_kept_for_a_bounded_number(
    table, spawn, monkeypatch
):
    """An engine lives for hours and every chat, step and sub-agent on it has a key of its
    own. The longest gone are forgotten first; a session still on its engine never is."""
    monkeypatch.setattr(rof, "MAX_LAST_ENGINES", 4)

    async def scenario():
        [anchor] = await _settled(table, spawn, [_key("anchor")])
        for i in range(12):
            await _leave(table, await _settled(table, spawn, [_key(i)]), unconfirmed=False)
        return anchor.runtime

    engine = asyncio.run(scenario())
    assert list(table._last_for_session) == [_key(i) for i in ("anchor", 9, 10, 11)]
    assert table._last_for_session[_key("anchor")].runtime is engine


def test_an_unconfirmed_close_answered_later_leaves_no_row(table, spawn):
    async def scenario():
        _anchor, a, b = await _settled(table, spawn, [_key("anchor"), _key("a"), _key("b")])
        await _leave(table, [a], unconfirmed=True)
        a.runtime._unconfirmed_teardowns.clear()
        await _leave(table, [b], unconfirmed=True)

    asyncio.run(scenario())
    [entry] = table._entries
    assert list(entry.unconfirmed) == [_key("b")]


@pytest.mark.parametrize("answered", [True, False], ids=["loaded", "refused"])
def test_a_chat_whose_load_was_given_up_goes_back_until_it_settled(
    table, spawn, monkeypatch, answered
):
    """The engine finishes a load its chat stopped waiting for and then owns the session, so
    a load of it anywhere else ends in prompts refused. Its start burst sent the chat on."""
    chat, sid = _key("a"), "sess_a"

    async def scenario():
        [anchor, left] = await _settled(table, spawn, [_key("anchor"), chat])
        engine = anchor.runtime
        answer, closed = asyncio.Event(), []

        async def evict(session_id: str) -> bool:
            closed.append(session_id)
            return True

        async def load() -> None:
            await answer.wait()
            if not answered:
                raise RuntimeError("no such session")

        engine.acp_backend, engine.evict_session = ACP_BACKEND_KAS, evict
        giving_up = asyncio.ensure_future(
            abandoned_load_fabric.load_or_close(engine, sid, chat, load())
        )
        await asyncio.sleep(0)
        giving_up.cancel()
        await asyncio.gather(giving_up, return_exceptions=True)
        await table.release(left.lease)
        for i in range(rof.START_BURST):  # the engine takes no other start now
            assert (await table.acquire("k", _key(i), spawn, cap=64)).runtime is engine
        other = await table.acquire("k", _key("other"), spawn, cap=64)
        assert other.runtime is not engine
        first = await table.acquire("k", chat, spawn, cap=64)
        await table.release(first.lease)
        answer.set()
        await abandoned_load_fabric.wait_closed(engine, sid)
        after = await table.acquire("k", chat, spawn, cap=64)
        return engine, first.runtime, after.runtime, closed

    engine, first, after, closed = asyncio.run(scenario())
    assert first is engine
    assert after is not engine, "settled: placed as any other"
    assert closed == ([sid] if answered else [])
