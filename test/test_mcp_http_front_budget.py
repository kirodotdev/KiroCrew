"""The front's connections and its sessions' socket pairs share one descriptor budget.

Each kept MCP session holds a pair (2 descriptors) after its request ended. A pair is
counted from the step that opens it until each end closes, whatever ended the session.
"""

from __future__ import annotations

import asyncio
import gc
import os
from types import SimpleNamespace
from typing import Any

import pytest
from test_mcp_http_front_rejoin import TOKEN, _frame, daemon

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import http_front, http_front_budget, http_rule
from kiro_crew.testing.wait import async_wait_until, finished

__all__ = ["daemon"]


def _held() -> int:
    return http_front_budget._HELD[0]


@pytest.fixture(autouse=True)
def _nothing_held():
    gc.collect()  # a pair an earlier test left unclosed goes back now
    before = _held()
    yield
    gc.collect()
    assert _held() == before


@pytest.fixture
def limit(monkeypatch):
    """Set the soft limit so that *room* descriptors fit under the pairs' line."""

    def set_room(room: int) -> None:
        soft = -(-(_held() + room) * 8 // 5)
        monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: soft)

    return set_room


def _grant() -> Any:
    grant = http_front._Grant(None, os.getpid(), None, "stub", {"srv": {"type": "register"}})
    grant.rule = http_rule.NOT_IN_FORCE
    return grant


def test_a_pair_past_the_line_is_refused_and_a_closed_one_makes_room(limit):
    limit(4)
    first, second = http_front.open_pair(), http_front.open_pair()
    with pytest.raises(OSError):
        http_front.open_pair()
    for end in first:
        end.close()
        end.close()  # a second close gives nothing back twice
    third = http_front.open_pair()
    for end in (*second, *third):
        end.close()


def test_an_end_collected_unclosed_gives_its_place_back(limit):
    limit(2)
    pair = http_front.open_pair()
    assert not http_front.room_for_pairs(1)
    with pytest.warns(ResourceWarning):
        del pair
        gc.collect()
    assert http_front.room_for_pairs(1)


def test_open_connections_count_against_the_pairs(limit, monkeypatch):
    limit(4)
    server = SimpleNamespace(_connections={1: None, 2: None, 3: None})
    monkeypatch.setitem(http_front._STATE, "runner", SimpleNamespace(server=server))
    assert not http_front.room_for_pairs(1)
    server._connections.clear()
    assert http_front.room_for_pairs(2)


def test_no_readable_limit_bounds_no_pair(monkeypatch):
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: 0)
    assert http_front.room_for_pairs(1_000_000)


def test_the_pairs_leave_room_for_connections_and_both_leave_the_daemons(monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(platform_compat, "nofile_soft_limit", lambda: 1024)
        patched.setattr(http_front_budget, "_HELD", [640])  # five eighths: no more pairs
        assert not http_front.room_for_pairs(1)
        server = SimpleNamespace(_connections={})
        server.connection_made = lambda _h, _t: server._connections.setdefault(
            len(server._connections)
        )
        http_front._cap_connections(server)
        closed: list[int] = []
        for n in range(1, 130):
            server.connection_made(None, SimpleNamespace(close=lambda n=n: closed.append(n)))
        assert closed == [129]  # 640 + 128 is three quarters; the last quarter is the daemon's


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["ready", "refused", "hang up", "cancelled"])
async def test_each_way_a_session_ends_gives_its_pair_back(ends):
    asked = asyncio.Event()

    async def serve(reader: Any, writer: Any, _identity: Any) -> None:
        await reader.readline()
        if ends == "refused":
            writer.write(b'{"type":"refused","reason":"no"}\n')
        elif ends != "hang up":
            writer.write(b'{"type":"registered"}\n')
            await reader.readline()
            asked.set()
            if ends == "ready":
                writer.write(b'{"type":"ready"}\n')
            await reader.read()
        writer.close()

    before = _held()
    session = http_front._VirtualSession(_grant(), "srv")
    opening = asyncio.ensure_future(session.open(serve))
    if ends == "ready":
        await finished(opening, "the open")
        assert _held() == before + 2
        session.close()
    elif ends == "cancelled":
        await finished(asked.wait(), "the backend asked for")
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
    else:
        with pytest.raises(ConnectionError):
            await finished(opening, "the open")
    # Held here still: its sockets close by themselves, not with the collector.
    await async_wait_until(lambda: _held() == before)
    assert session.closed


@pytest.mark.asyncio
async def test_a_full_budget_opens_no_session_and_keeps_a_new_ones_stubs(
    limit, monkeypatch, daemon
):
    limit(1)
    assert await http_front._open_virtual(_grant(), "srv") is None
    monkeypatch.setitem(http_front._STATE, "port", 1)
    frame = _frame(regrant=False, servers=("kirocrew-core",))
    answer = http_front.apply_grant(frame, os.getpid(), os.getpid())
    assert answer == {"type": "http-refused", "reason": "full"}
    assert http_front.token_digest(TOKEN) not in http_front._GRANTS
    # A session that already holds http entries is granted again whatever is left.
    frame = _frame(servers=("kirocrew-core",))
    assert http_front.apply_grant(frame, os.getpid(), os.getpid())["type"] == "http-granted"


@pytest.mark.asyncio
async def test_a_session_waits_out_a_shortage_that_passes(limit, monkeypatch):
    """Refused, its engine would never ask for that server again in the chat."""
    limit(1)  # half a pair
    looked = asyncio.Event()
    real = http_front.open_pair

    def open_pair(background: bool) -> Any:
        looked.set()
        return real(background)

    monkeypatch.setattr(http_front, "open_pair", open_pair)
    waiting = asyncio.ensure_future(http_front.pair_when_room(asyncio.Event()))
    await finished(looked.wait(), "the first look")
    assert not waiting.done()
    limit(2)
    for end in await finished(waiting, "the pair once it fits"):
        end.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["its close", "the bound"])
async def test_the_wait_for_room_ends_with_the_session_or_its_bound(limit, monkeypatch, ends):
    limit(1)  # half a pair
    ended = asyncio.Event()
    if ends == "its close":
        ended.set()
    else:
        monkeypatch.setattr(http_front_budget, "ROOM_WAIT_SECS", 0.0)
    with pytest.raises(ConnectionError if ends == "its close" else OSError):
        await finished(http_front.pair_when_room(ended), "the end of the wait")
