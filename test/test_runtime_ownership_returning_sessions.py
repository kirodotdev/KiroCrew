"""Where a session goes when it comes back to the shared engines, and what counts as starting.

Pins runtime-ownership.md: a returning session goes back to its last engine only under
that engine's start burst, and a background task's lease takes none of the burst.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import cpu_lane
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


async def _leave(table, placed):
    """Each lease goes back as ``shutdown_shared`` gives it."""
    for got in placed:
        await table.release(got.lease, keep_spare=True)


def test_ten_returning_sessions_put_at_most_a_start_burst_on_their_engine(table, spawn):
    async def scenario():
        keys = [_key(i) for i in range(10)]
        anchor, *left = await _settled(table, spawn, [_key("anchor"), *keys])
        await _leave(table, left)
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
        await _leave(table, second[1:])
        return second[0].runtime, await table.acquire("k", _key("c"), spawn, cap=64)

    engine, back = asyncio.run(scenario())
    assert back.runtime is engine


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
