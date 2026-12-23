"""A per-chat copy's first start may lose; the chat's handshake waits for its next one.

The engine drops a server for the whole session when its ``initialize`` fails. A
copy's first start can lose a race it does not own (a config save between its
sandbox pass and the pin), and the copy already schedules its next start, so the
handshake waits for that one instead of answering the first failure.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import mcp_http_front_helpers
import pytest

from kiro_crew.mcp_gateway import http_front, http_per_chat
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import finished

#: The shared fixture, bound here by name so pytest registers it for this module.
record_dir = mcp_http_front_helpers.record_dir

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}


class _Timers:
    """``asyncio`` as ``http_per_chat`` sees it: a sleep passes on the test's clock."""

    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, delay: float, result: Any = None) -> Any:
        self.clock.advance(max(delay, 0.001))  # never less than the clock can show
        await asyncio.sleep(0)
        return result


@pytest.fixture(autouse=True)
def clock(_floor_monkeypatch) -> ManualClock:
    """No start is due until a wait of the product's own moves this clock."""
    clock = ManualClock()
    clock.install(_floor_monkeypatch, http_per_chat)
    _floor_monkeypatch.setattr(http_per_chat, "asyncio", _Timers(clock))
    return clock


class _Virtual:
    def __init__(self, fail: str) -> None:
        self.fail = fail
        self.closed = False

    async def open(self, serve: Any) -> None:
        if self.fail:
            raise ConnectionError(self.fail)

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg["id"], "result": _INIT_RESULT}

    async def send(self, msg: dict[str, Any]) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def _copy(fails: list[str], key: str) -> http_per_chat.PerChatCopy:
    starts: list[str] = list(fails)

    def open_virtual() -> tuple[_Virtual, None]:
        return _Virtual(starts.pop(0) if starts else ""), None

    return http_per_chat.copy_for(key, "browser", "rk", open_virtual)


@pytest.mark.asyncio
async def test_the_handshake_survives_one_failed_first_start(record_dir: Path) -> None:
    copy = _copy(["backend gone: exit rc=1"], "first-start")
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        session.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}),
        "the chat's initialize",
    )
    assert "error" not in reply
    assert copy.running


class _EarlyTimers(_Timers):
    """A timer longer than 20 ms (Windows' grain) fires that much early."""

    async def sleep(self, delay: float, result: Any = None) -> Any:
        return await super().sleep(delay - 0.02 if delay > 0.02 else delay, result)


@pytest.mark.asyncio
async def test_an_early_timer_does_not_answer_the_first_failure(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch, clock: ManualClock
) -> None:
    monkeypatch.setattr(http_per_chat, "asyncio", _EarlyTimers(clock))
    copy = _copy(["backend gone: exit rc=1"], "early-timer")
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        session.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}),
        "the chat's initialize",
    )
    assert "error" not in reply


class _SessionEndsInWait(_EarlyTimers):
    """The chat's session ends while its handshake waits for the copy's next start."""

    def __init__(self, clock: ManualClock) -> None:
        super().__init__(clock)
        self.session: Any = None

    async def sleep(self, delay: float, result: Any = None) -> Any:
        self.session.close()
        return await super().sleep(delay, result)


@pytest.mark.asyncio
async def test_a_session_that_ended_in_the_wait_starts_nothing(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch, clock: ManualClock
) -> None:
    timers = _SessionEndsInWait(clock)
    monkeypatch.setattr(http_per_chat, "asyncio", timers)
    copy = _copy(["backend gone: exit rc=1"], "ended-in-wait")
    timers.session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        timers.session.request(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}
        ),
        "the chat's initialize",
    )
    assert reply["error"]["message"] == "the chat's session ended"
    assert not copy.running


@pytest.mark.asyncio
async def test_a_second_failed_start_is_answered_with_its_failure(record_dir: Path) -> None:
    copy = _copy(["backend gone: exit rc=1", "backend gone: exit rc=1"], "two-fails")
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        session.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}),
        "the chat's initialize",
    )
    assert "did not start" in reply["error"]["message"]
    assert not copy.running


@pytest.mark.asyncio
async def test_only_the_first_failure_since_a_success_is_waited_for(record_dir: Path) -> None:
    copy = _copy(["backend gone: exit rc=1", "backend gone: exit rc=1"], "third-start")
    assert await copy._ensure() is not None
    copy._retry_at = 0.0  # the copy's next start is due now
    assert await copy._ensure() is not None
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        session.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}),
        "the chat's initialize",
    )
    # Two failures: the next start is 2 s away, and this handshake does not wait for it.
    assert "did not start" in reply["error"]["message"]
    assert copy._failures == 2 and not copy.running


@pytest.mark.asyncio
async def test_a_first_start_that_fails_in_the_stop_is_not_waited_for(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next start is the next daemon's: the front closes the connection unanswered."""
    monkeypatch.setitem(http_front._STATE, "stopping", True)
    copy = _copy(["backend gone: exit rc=1"], "fails-in-stop")
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}
    with pytest.raises(ConnectionError, match="did not start"):
        await finished(session.request(init), "the chat's initialize")
    assert copy._failures == 1 and not copy.running


class _AnotherSessionFails(_EarlyTimers):
    """During the wait, another session's start fails and pushes the copy's retry out."""

    def __init__(self, clock: ManualClock) -> None:
        super().__init__(clock)
        self.copy: Any = None
        self.asked: list[float] = []

    async def sleep(self, delay: float, result: Any = None) -> Any:
        self.asked.append(delay)
        if len(self.asked) == 1:
            self.copy._failures = 2
            self.copy._retry_at += 6.0  # flake-ok: a due time moved, never waited for
        return await super().sleep(delay, result)


@pytest.mark.asyncio
async def test_the_wait_keeps_the_due_time_it_started_with(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch, clock: ManualClock
) -> None:
    timers = _AnotherSessionFails(clock)
    monkeypatch.setattr(http_per_chat, "asyncio", timers)
    copy = timers.copy = _copy(["backend gone: exit rc=1"], "moved-due")
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        session.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}),
        "the chat's initialize",
    )
    # At the first due time the copy's retry is not due yet: the last failure is answered.
    assert "did not start" in reply["error"]["message"]
    assert sum(timers.asked) < 1.1 and not copy.running
