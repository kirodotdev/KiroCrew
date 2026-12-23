"""A full front refuses a background session before a person's.

The front's connections and socket pairs share one descriptor budget. Each of its lines
leaves a share for the sessions a person waits on, theirs or their conductor's.
"""

from __future__ import annotations

import gc
import os
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from mcp_http_front_helpers import release, start_front

from kiro_crew import platform_compat
from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON
from kiro_crew.mcp_gateway import http_front, http_front_budget


@pytest.fixture(autouse=True)
def _nothing_held(_floor_monkeypatch):
    gc.collect()  # a pair an earlier test left unclosed goes back now
    _floor_monkeypatch.setattr(http_front_budget, "_HELD", [0])
    _floor_monkeypatch.setattr(http_front_budget, "_LATE", set())


def _grant(origin: str) -> Any:
    return SimpleNamespace(caller=SimpleNamespace(origin=origin))


def _filled(soft: int, monkeypatch) -> tuple[Any, list[Any]]:
    """A server whose connections are ``(handler, transport)`` pairs; what it closed."""
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: soft)
    server, closed = SimpleNamespace(_connections={}), []
    server.connection_made = lambda h, t: server._connections.setdefault(h, t)
    http_front._cap_connections(server)

    def connect() -> Any:
        handler = object()
        transport = SimpleNamespace(close=lambda: closed.append(handler))
        server.connection_made(handler, transport)
        return SimpleNamespace(protocol=handler, transport=transport)

    server.connect = connect
    return server, closed


def test_rf_row_55_a_full_front_turns_a_worker_away_and_takes_a_person(monkeypatch):
    server, closed = _filled(1024, monkeypatch)  # cap 512, of which 64 are a person's
    early = [server.connect() for _ in range(448)]
    http_front.turn_away_late(early[-1], _grant(""))
    worker, person, conductor = (server.connect() for _ in range(3))
    assert closed == []  # not told apart until each one's first request
    with pytest.raises(web.HTTPServiceUnavailable):
        http_front.turn_away_late(worker, _grant(""))
    http_front.turn_away_late(person, _grant(ORIGIN_PERSON))
    http_front.turn_away_late(conductor, _grant(ORIGIN_CONDUCTOR))
    assert closed == [worker.protocol]
    # A connection taken stays taken, whatever its later requests carry.
    http_front.turn_away_late(person, _grant(""))
    while len(server._connections) < 512:
        server.connect()
    assert closed == [worker.protocol]
    over = server.connect()
    assert closed == [worker.protocol, over.protocol]  # the cap holds for everyone


def test_rf_row_55_a_connection_with_no_live_grant_takes_no_share_of_a_persons(monkeypatch):
    server, closed = _filled(1024, monkeypatch)
    for _ in range(448):
        server.connect()
    stranger = server.connect()
    with pytest.raises(web.HTTPServiceUnavailable):
        http_front.turn_away_late(stranger, None)
    assert closed == [stranger.protocol]


def test_rf_row_55_the_shared_budget_keeps_a_share_too(monkeypatch):
    server, closed = _filled(1024, monkeypatch)
    http_front_budget._HELD[0] = 704  # eleven sixteenths, held by sessions' pairs
    with pytest.raises(web.HTTPServiceUnavailable):
        http_front.turn_away_late(server.connect(), _grant(""))
    http_front.turn_away_late(server.connect(), _grant(ORIGIN_PERSON))
    assert len(closed) == 1


@pytest_asyncio.fixture
async def front(monkeypatch):
    monkeypatch.setattr(http_front, "_register_for", lambda name, *_a: {"server_name": name})
    monkeypatch.setattr(http_front, "_open_ahead", lambda _grant: None)
    await start_front(None)
    yield http_front
    await http_front.stop()
    release()


@pytest.mark.asyncio
async def test_rf_row_55_a_workers_grant_is_refused_before_a_persons(front, monkeypatch):
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: 1024)
    http_front_budget._HELD[0] = 576  # nine sixteenths

    def ask(token: str, origin: str) -> dict[str, Any]:
        frame = {
            "type": "http_grant",
            "token": token * 64,
            "pid": os.getpid(),
            "stub_session_token": f"stub-{token}",
            "caller": {"session_key": f"dashboard:{token}", "origin": origin},
            "servers": {"kirocrew-core": []},
        }
        return http_front.apply_grant(frame, os.getpid(), os.getpid())

    assert ask("a", "") == {"type": "http-refused", "reason": "full"}
    assert ask("b", ORIGIN_PERSON)["served"] == ["kirocrew-core"]
    http_front_budget._HELD[0] = 640  # five eighths: full for everyone
    assert ask("c", ORIGIN_PERSON) == {"type": "http-refused", "reason": "full"}
    http_front._GRANTS.clear()
