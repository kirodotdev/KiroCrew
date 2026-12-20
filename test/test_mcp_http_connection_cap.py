"""The http front's connection cap is the pushed head's rule: connections against half the
soft descriptor limit; the socketpairs the sessions hold are not counted."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import http_front


def _server(connections: int) -> SimpleNamespace:
    server = SimpleNamespace(_connections={i: None for i in range(connections)})
    server.connection_made = lambda _h, _t: server._connections.setdefault(len(server._connections))
    http_front._cap_connections(server)
    return server


@pytest.mark.parametrize("soft", [1024, 4096, 10240, 65536])
def test_half_the_soft_limit_in_connections(monkeypatch, soft):
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: soft)
    server, closed = _server(soft // 2 - 1), []
    transport = SimpleNamespace(close=lambda: closed.append(1))
    server.connection_made(None, transport)  # the (soft/2)-th connection
    assert closed == []
    server.connection_made(None, transport)
    assert closed == [1]


def test_sessions_holding_pairs_do_not_lower_the_connections_accepted(monkeypatch):
    """No pair count exists: whatever the sessions hold, 512 connections fit at 1,024."""
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: 1024)
    monkeypatch.setitem(http_front._STATE, "pairs", 10_000)  # a pair count, which nothing reads
    server, closed = _server(511), []
    server.connection_made(None, SimpleNamespace(close=lambda: closed.append(1)))
    assert closed == []
