"""With the runtime fabric on gatewayd asks for a soft descriptor limit of 65,536 at its own
front start; the gateway, and every other child it starts, keep main's 10,240 raise.

The front's cap counts connections against half the soft limit (``test_mcp_http_connection_cap``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat, platform_compat_runtime
from kiro_crew.mcp_gateway import (
    gatewayd_fabric,
    http_front,
    http_front_budget,
    http_listener,
    manager_http_regrant,
)


def _asked(monkeypatch) -> list[int]:
    asked: list[int] = []
    monkeypatch.setattr(platform_compat, "raise_nofile_soft_limit", asked.append)
    return asked


@pytest.mark.usefixtures("runtime_fabric_on")
def test_gatewayd_asks_for_65536_at_its_front_start(monkeypatch, tmp_path):
    asked = _asked(monkeypatch)
    monkeypatch.setattr(http_listener, "adopt_handed", lambda _fd: None)
    log = SimpleNamespace(info=lambda *a: None, warning=lambda *a, **k: None)
    asyncio.run(gatewayd_fabric.start_front(None, -1, tmp_path / "sock", None, log))
    assert asked == [65536]


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_gateways_own_limit_is_left_alone_at_the_spawn(monkeypatch, request, fabric):
    """The gateway spawns gatewayd with the front's socket and asks for nothing, so its own
    limit, and every other child's, stays main's."""
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    asked = _asked(monkeypatch)
    monkeypatch.setattr(http_listener, "SUPPORTED", True)
    monkeypatch.setattr(http_listener, "_HELD", {})
    sock = SimpleNamespace(
        fileno=lambda: 9, getsockname=lambda: ("127.0.0.1", 1), close=lambda: None
    )
    monkeypatch.setattr(http_listener, "bind_listener", lambda: sock)
    manager_http_regrant.spawn_args("/tmp/sock")
    assert asked == []


@pytest.mark.parametrize(("hard", "want"), [(4096, 4096), (1_000_000, 65536)])
def test_the_raise_stops_at_the_hard_limit(monkeypatch, hard, want):
    resource = SimpleNamespace(RLIMIT_NOFILE=7, getrlimit=lambda _r: (1024, hard), set=[])
    resource.setrlimit = lambda _r, pair: resource.set.append(pair)
    monkeypatch.setattr(platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(platform_compat, "resource", resource, raising=False)
    platform_compat_runtime.raise_nofile_soft_limit(65536)
    assert resource.set == [(want, hard)]


def test_windows_has_no_limit_to_raise(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    platform_compat_runtime.raise_nofile_soft_limit(65536)  # returns before any rlimit call
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: 0)
    assert http_front._connection_cap() == http_front_budget._WINDOWS_CONNECTIONS


def test_the_cap_log_names_what_to_raise_once_a_minute(monkeypatch, caplog):
    monkeypatch.setattr(platform_compat, "nofile_soft_limit", lambda: 4)
    monkeypatch.setitem(http_front._STATE, "cap_warned", -60.0)
    server = SimpleNamespace(_connections={0: None, 1: None})
    server.connection_made = lambda _h, _t: server._connections.setdefault(len(server._connections))
    http_front._cap_connections(server)
    for _ in range(3):
        server.connection_made(None, SimpleNamespace(close=lambda: None))
    lines = [r.getMessage() for r in caplog.records if "http MCP cap" in r.getMessage()]
    assert lines == ["http MCP cap of 2 connections: refused; raise ulimit -n"]
