"""A per-chat copy's first start may lose; the chat's handshake waits for its next one.

The engine drops a server for the whole session when its ``initialize`` fails. A
copy's first start can lose a race it does not own (a config save between its
sandbox pass and the pin), and the copy already schedules its next start, so the
handshake waits for that one instead of answering the first failure.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_front, http_per_chat, per_chat_record
from kiro_crew.testing.wait import finished

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}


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


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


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


class _EarlyTimers:
    """``asyncio`` as seen by ``http_per_chat``, its timers firing up to 20 ms early (Windows' grain)."""

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, delay: float, result: Any = None) -> Any:
        await asyncio.sleep(delay - min(0.02, delay / 2))
        return result


@pytest.mark.asyncio
async def test_an_early_timer_does_not_answer_the_first_failure(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_per_chat, "asyncio", _EarlyTimers())
    copy = _copy(["backend gone: exit rc=1"], "early-timer")
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await finished(
        session.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}),
        "the chat's initialize",
    )
    assert "error" not in reply


class _SessionEndsInWait(_EarlyTimers):
    """The chat's session ends while its handshake waits for the copy's next start."""

    def __init__(self) -> None:
        self.session: Any = None

    async def sleep(self, delay: float, result: Any = None) -> Any:
        self.session.close()
        return result


@pytest.mark.asyncio
async def test_a_session_that_ended_in_the_wait_starts_nothing(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timers = _SessionEndsInWait()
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

    def __init__(self) -> None:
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
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timers = _AnotherSessionFails()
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
