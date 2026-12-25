"""Kiro Crew's own servers start first on the front too.

KAS starts a session's servers in array order, a few at a time, and session start waits for
Kiro Crew's own. With the runtime fabric on they are ``http`` elements with no ``command``,
which main's rule reads as a user's remote servers: they started behind the chat's others.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp.kas_agents_session_hoist import _managed_first, hoist_servers_for_session
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import http_session

_STUB_ARGS = ["-m", "kiro_crew.mcp_gateway.stub", "--server"]


@pytest.fixture(autouse=True)
def _on(_floor_monkeypatch):
    _floor_monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")


@pytest.fixture
def front(monkeypatch):
    """``front(name)``: the element this gateway sends in place of *name*'s stub."""
    granted: dict[Any, Any] = {}
    monkeypatch.setattr(http_session, "_GRANTED", granted)

    def make(name: str) -> dict[str, Any]:
        token = f"minted-{name}"
        granted[name] = SimpleNamespace(frame={"token": token})
        return _remote(name, f"Bearer {token}")

    return make


def _remote(name: str, bearer: str = "Bearer users-own") -> dict[str, Any]:
    headers = [{"name": "Authorization", "value": bearer}]
    return {"name": name, "type": "http", "url": "http://127.0.0.1:1/mcp", "headers": headers}


def _stub(name: str) -> dict[str, Any]:
    return {"name": name, "command": "python", "args": [*_STUB_ARGS, name], "env": []}


def _names(servers: list[dict[str, Any]]) -> list[str]:
    return [e["name"] for e in servers]


def _mixed(front) -> list[dict[str, Any]]:
    return [
        front("user-pooled"),
        _remote("user-remote"),
        front("kirocrew-core"),
        {"name": "user-local", "command": "x", "args": [], "env": []},
        front("kirocrew-dashboard"),
        front("kirocrew-cron"),
        _stub("user-stub"),
    ]


def test_crews_own_go_first_on_the_front(front):
    assert _names(_managed_first(_mixed(front))) == [
        "kirocrew-cron",
        "kirocrew-dashboard",
        "kirocrew-core",
        "user-remote",
        "user-local",
        "user-pooled",
        "user-stub",
    ]


def test_the_order_is_the_one_the_stubs_have(front):
    fronted = _mixed(front)
    stubs = [_stub(e["name"]) if http_session.stands_for_stub(e) else e for e in fronted]
    assert _names(_managed_first(fronted)) == _names(_managed_first(stubs))


def test_a_users_remote_server_with_one_of_those_names_is_not_moved(front):
    servers = [front("user-pooled"), _remote("user-remote"), _remote("kirocrew-core")]
    assert _names(_managed_first(servers)) == ["user-remote", "kirocrew-core", "user-pooled"]


def test_the_session_array_goes_out_in_that_order(front):
    """A new session, a resumed one and a sub-agent's all compose their array here."""
    agents = [{"id": "a", "mcpServers": {"mine": {"command": "x"}}}]
    _, array = hoist_servers_for_session(agents, "a", _mixed(front))
    assert _names(array)[:3] == ["kirocrew-cron", "kirocrew-dashboard", "kirocrew-core"]
    assert _names(array)[-2:] == ["user-pooled", "user-stub"]


def test_off_the_order_is_mains(front, monkeypatch):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    servers = _mixed(front)
    assert _managed_first(servers) == servers
