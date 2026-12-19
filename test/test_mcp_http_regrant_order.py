"""The gateway's re-grant pass grants the sessions a person waits on first.

The pass sends one grant frame after another, and at hundreds of sessions it takes
tens of seconds: a person's chat is re-granted first, then a conductor's, then the
rest, each group in the order it always had.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON
from kiro_crew.mcp_gateway import http_session

SOCK = "/sock-order"
DAEMON = 4242


def _record(stub: str, origin: str = "") -> http_session._Granted:
    caller: dict[str, Any] = {"session_key": f"dashboard:{stub}"}
    if origin:
        caller["origin"] = origin
    frame = {"type": "http_grant", "pid": os.getpid(), "stub_session_token": stub, "caller": caller}
    return http_session._Granted(SOCK, frame, port=1, daemon_pid=DAEMON - 1)


@pytest.mark.asyncio
async def test_person_sessions_first_then_the_conductors_then_the_rest(monkeypatch):
    records = [
        _record("worker-a"),
        _record("conductor-b", ORIGIN_CONDUCTOR),
        _record("person-c", ORIGIN_PERSON),
        _record("worker-d"),
        _record("person-e", ORIGIN_PERSON),
        _record("conductor-f", ORIGIN_CONDUCTOR),
    ]
    sent: list[str] = []

    async def grant(socket_path: str, frame: dict[str, Any]) -> tuple[int, int, Any, list[str]]:
        sent.append(frame["stub_session_token"])
        return 1, DAEMON, [], []

    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        return {"type": "http-regrant-done"}

    monkeypatch.setattr(
        http_session, "_GRANTED", {r.frame["stub_session_token"]: r for r in records}
    )
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda path: DAEMON)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda path: 1)
    assert await http_session.regrant_after_restart(SOCK, DAEMON) == 6
    assert sent == ["person-c", "person-e", "conductor-b", "conductor-f", "worker-a", "worker-d"]


@pytest.mark.parametrize("caller", ["dashboard:x", ["person"], 7, None])
@pytest.mark.asyncio
async def test_a_record_whose_caller_is_not_a_dict_goes_with_the_rest(monkeypatch, caller):
    odd = _record("odd")
    odd.frame["caller"] = caller
    records = [odd, _record("person-a", ORIGIN_PERSON), _record("worker-b")]
    sent: list[str] = []

    async def grant(socket_path: str, frame: dict[str, Any]) -> tuple[int, int, Any, list[str]]:
        sent.append(frame["stub_session_token"])
        return 1, DAEMON, [], []

    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        return {"type": "http-regrant-done"}

    monkeypatch.setattr(
        http_session, "_GRANTED", {r.frame["stub_session_token"]: r for r in records}
    )
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda path: DAEMON)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda path: 1)
    assert await http_session.regrant_after_restart(SOCK, DAEMON) == 3
    assert sent == ["person-a", "odd", "worker-b"]
