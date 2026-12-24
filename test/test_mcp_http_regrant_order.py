"""The gateway's re-grant pass grants the sessions a person waits on first.

The pass sends one grant frame after another, and at hundreds of sessions it takes
tens of seconds: a person's chat is re-granted first, then a conductor's, then the
rest, each group in the order it always had.
"""

from __future__ import annotations

import asyncio
import itertools
import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON
from kiro_crew.mcp_gateway import http_session
from kiro_crew.testing.wait import async_wait_until, finished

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


class _Daemon:
    """Answers each grant at once; one named in ``stuck`` runs out of time once ``after``
    others were taken, as a server's file on a mount that hangs keeps it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, stubs: list[str], after: int) -> None:
        self.records = {s: _record(s) for s in stubs}
        self.stuck: set[str] = set()
        self.after, self.enough = after, asyncio.Event()
        self.sent: list[str] = []
        self.asked: list[str] = []
        monkeypatch.setattr(http_session, "_GRANTED", self.records)
        monkeypatch.setattr(http_session, "_PASS_TOLD", {})
        monkeypatch.setattr(http_session, "_SLOW_GRANT_SECS", 0)
        monkeypatch.setattr(http_session, "_grant", self.grant)
        monkeypatch.setattr(http_session, "_ask", self.ask)
        monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda path: DAEMON)
        monkeypatch.setattr(http_session.http_listener, "held_port", lambda path: 1)
        # Two grants can run out of time within one step of the host's clock.
        steps = itertools.count(1.0)
        monkeypatch.setattr(http_session, "time", SimpleNamespace(monotonic=lambda: next(steps)))

    async def grant(self, _path: str, frame: dict[str, Any]) -> tuple[int, int, Any, list[str]]:
        stub = frame["stub_session_token"]
        self.sent.append(stub)
        if stub in self.stuck:
            await self.enough.wait()
            raise asyncio.TimeoutError
        self.after -= 1
        if self.after <= 0:
            self.enough.set()
        return 1, DAEMON, [], []

    async def ask(self, _path: str, frame: dict[str, Any]) -> Any:
        self.asked.append("done" if "regrant_done" in frame else "handshakes")
        return {"type": "http-regrant-done", "handshakes": []}

    async def run(self) -> int:
        self.sent.clear()
        self.asked.clear()
        return await finished(http_session.regrant_after_restart(SOCK, DAEMON), "the pass")


@pytest.mark.asyncio
async def test_a_grant_that_hangs_keeps_no_other_chat_from_its_own(monkeypatch):
    daemon = _Daemon(monkeypatch, ["stuck-1", "a", "stuck-2", "b"], after=2)
    daemon.stuck = {"stuck-1", "stuck-2"}
    assert await daemon.run() == 2
    assert daemon.sent == ["stuck-1", "a", "stuck-2", "b"]
    # Not over while a record is pending; what the granted ones need is still carried.
    assert daemon.asked == ["handshakes"] and http_session._PASS_TOLD == {}

    # Later passes ask for one that still hangs, the longest untried first, behind the rest.
    daemon.records["new"] = _record("new")
    assert await daemon.run() == 1
    assert daemon.sent == ["new", "stuck-1"]
    assert await daemon.run() == 0
    assert daemon.sent == ["stuck-2"]

    daemon.stuck = set()
    assert await daemon.run() == 2
    assert daemon.sent == ["stuck-1", "stuck-2"] and daemon.asked == ["done", "handshakes"]


@pytest.mark.asyncio
async def test_a_daemon_that_answers_no_grant_is_asked_for_few(monkeypatch):
    most = http_session._MAX_SLOW_GRANTS
    stubs = [f"s{n}" for n in range(most + 5)]
    daemon = _Daemon(monkeypatch, stubs, after=99)
    daemon.stuck = set(stubs)
    passing = asyncio.ensure_future(daemon.run())
    await async_wait_until(lambda: len(daemon.sent) == most)
    for _ in range(20):
        await asyncio.sleep(0)
    assert daemon.sent == stubs[:most]
    daemon.enough.set()  # each runs out of time now
    assert await passing == 0
    assert daemon.sent == stubs[:most] and daemon.asked == ["handshakes"]


@pytest.mark.asyncio
async def test_a_daemon_that_is_gone_ends_the_pass_at_once(monkeypatch):
    daemon = _Daemon(monkeypatch, ["a", "b"], after=9)

    async def refused(_path: str, frame: dict[str, Any]) -> Any:
        daemon.sent.append(frame["stub_session_token"])
        raise ConnectionRefusedError

    monkeypatch.setattr(http_session, "_grant", refused)
    monkeypatch.setattr(http_session, "_SLOW_GRANT_SECS", None)
    assert await daemon.run() == 0
    assert daemon.sent == ["a"] and daemon.asked == []
