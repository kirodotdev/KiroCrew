"""Pushed MCP events (``events/stream``) reach the Event service through the gateway holder.

The harness of ``test_mcp_event_holder.py``: a real gatewayd in-process, a real kiro-cli
stub, a real ``events.db``. The backend is ``fake_push_events_server.py``, which offers its
event type by push only. Every frame it writes is checked against the pinned official
schema.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from test_mcp_event_holder import (
    _arrives,
    _backend_pids,
    _close,
    _daemon,
    _happen,
    _Inbox,
    _kiro_cli_stub,
    _source,
    _subscribe,
)

from kiro_crew import platform_compat as pc
from kiro_crew.events.api import Refused
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.skipif(pc.IS_WINDOWS, reason="claims resolve the peer's ancestry via SO_PEERCRED"),
]


@pytest.fixture
def paths(tmp_path: Path, short_sock_dir: Path) -> dict[str, Path]:
    """The layout of ``test_mcp_event_holder.paths``."""
    work = tmp_path / "ws"
    work.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    return {
        "sock": short_sock_dir / "gw.sock",
        "work": work,
        "home": home,
        "launches": tmp_path / "launches.txt",
        "subscribes": tmp_path / "subscribes.txt",
        "callers": tmp_path / "callers.txt",
        "events": tmp_path / "events.jsonl",
        "db": tmp_path / "data" / "events" / "events.db",
        "specs": tmp_path / "data" / "events" / "holders.json",
    }


SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "mcp_events_schema" / "schema.json").read_text(
        encoding="utf-8"
    )
)
_DEFS = {
    "notifications/events/active": "EventsActiveNotification",
    "notifications/events/event": "EventNotification",
    "notifications/events/heartbeat": "EventsHeartbeatNotification",
    "notifications/events/terminated": "EventsTerminatedNotification",
}


def _push(paths: dict[str, Path], **env: str) -> dict[str, str]:
    return {
        "FAKE_POOL_PUSH": "1",
        "FAKE_PUSH_FRAME_LOG": str(paths["work"] / "frames.jsonl"),
        "FAKE_PUSH_OPEN_LOG": str(paths["work"] / "opens.jsonl"),
        **env,
    }


def _jsonl(path: Path) -> list[Any]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _frames_match_the_schema(paths: dict[str, Path]) -> list[dict[str, Any]]:
    frames = _jsonl(paths["work"] / "frames.jsonl")
    for frame in frames:
        name = _DEFS.get(frame.get("method"))
        if name is not None:
            jsonschema.validate(frame, {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})
    return frames


@pytest.mark.asyncio
async def test_each_pushed_event_reaches_the_inbox_once_across_every_restart(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    env = _push(paths)
    try:
        async with _daemon(monkeypatch, paths, **env) as daemon, AsyncExitStack() as stack:
            kiro = await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            _happen(paths, "e1")
            _happen(paths, "other", topic="b")
            await _arrives(inbox, row_id, "e1")
            await kiro.close()
            _happen(paths, "e2")
            await _arrives(inbox, row_id, "e2")
            # The server is killed mid-stream: the next stream starts from the stored cursor.
            (pid,) = _backend_pids(daemon)
            os.kill(pid, signal.SIGKILL)
            _happen(paths, "e3")
            await _arrives(inbox, row_id, "e3")
        async with _daemon(monkeypatch, paths, **env):
            _happen(paths, "e4")
            await _arrives(inbox, row_id, "e4")
            # An event is owed until its send is recorded, so a stop in between sends it
            # again under the same id. This test counts sends: it stops with nothing owed.
            events = source._events
            await async_wait_until(
                lambda: events.outbox_size(row_id) == 0,
                off_loop=True,
                describe=lambda: "e4 stayed owed",
            )
            # This process restarts mid-stream: the row and its cursor come from events.db.
            await _close(source)
            source = _source(paths, inbox)
            await source.start()
            _happen(paths, "e5")
            await _arrives(inbox, row_id, "e5")
    finally:
        await _close(source)
    assert sorted(inbox.events) == sorted(
        f"evt_{row_id}_{_occ(e)}" for e in ("e1", "e2", "e3", "e4", "e5")
    )
    assert inbox.sends == 5  # one send, one wake, per event
    opens = _jsonl(paths["work"] / "opens.jsonl")
    # The first stream starts from now; every later one from a stored cursor.
    assert opens[0] == ["a", None] and all(isinstance(c, str) for _, c in opens[1:]), opens
    frames = _frames_match_the_schema(paths)
    assert any(f.get("method") == "notifications/events/event" for f in frames)


def _occ(event_id: str) -> str:
    from kiro_crew.events.mcp_source import occurrence_of

    return occurrence_of(event_id)


@pytest.mark.asyncio
async def test_two_rows_stream_side_by_side_on_one_connection(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths, **_push(paths)), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            row_a = await _subscribe(source, topic="a")
            row_b = await _subscribe(source, topic="b")
            _happen(paths, "a1", topic="a")
            _happen(paths, "b1", topic="b")
            await _arrives(inbox, row_a, "a1")
            await _arrives(inbox, row_b, "b1")
            assert not inbox.has(row_a, "b1") and not inbox.has(row_b, "a1")
            assert source.holders is not None
            assert len(source.holders._holders) == 1  # type: ignore[attr-defined]
    finally:
        await _close(source)
    _frames_match_the_schema(paths)


@pytest.mark.asyncio
async def test_an_idle_stream_sends_nothing_however_many_heartbeats_come(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    env = _push(paths, FAKE_PUSH_HEARTBEAT_MS="100")
    try:
        async with _daemon(monkeypatch, paths, **env), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            frames = paths["work"] / "frames.jsonl"
            await async_wait_until(
                lambda: sum(
                    1 for f in _jsonl(frames) if f.get("method") == "notifications/events/heartbeat"
                )
                >= 5,
                describe=lambda: "no heartbeats came",
            )
            assert inbox.sends == 0
            _happen(paths, "e1")
            await _arrives(inbox, row_id, "e1")
            assert inbox.sends == 1
    finally:
        await _close(source)
    _frames_match_the_schema(paths)


@pytest.mark.asyncio
async def test_terminated_ends_the_row_and_tells_its_chat(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths, **_push(paths)), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source, topic="terminate")

            def ended() -> bool:
                row = source._events.get(row_id)
                return row is not None and row["health"] == "gone"

            await async_wait_until(ended, describe=lambda: f"{source._events.get(row_id)!r}")
            # The chat is told once: the row's notice is its one send.
            await async_wait_until(lambda: inbox.sends == 1, describe=lambda: f"{inbox.events!r}")
    finally:
        await _close(source)
    _frames_match_the_schema(paths)


@pytest.mark.asyncio
async def test_a_stream_refused_at_once_is_the_subscribes_answer(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _Inbox()
    source = _source(paths, inbox)
    try:
        async with _daemon(monkeypatch, paths, **_push(paths)), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            with pytest.raises(Refused) as refused:
                await _subscribe(source, topic="ended")
            assert refused.value.code == "refused_by_server"
            assert "already_ended" in refused.value.reason
    finally:
        await _close(source)


class _OutInbox(_Inbox):
    """An inbox that is out (every send fails) until :attr:`out` is cleared."""

    def __init__(self) -> None:
        super().__init__()
        self.out = True
        self.tried = threading.Event()

    def send(self, *, address: str, event: dict) -> dict:
        if self.out:
            self.tried.set()
            raise ConnectionError("the inbox is out")
        return super().send(address=address, event=event)


@pytest.mark.asyncio
async def test_a_stream_takes_no_event_while_its_outbox_still_owes(
    monkeypatch: pytest.MonkeyPatch, paths: dict[str, Path]
) -> None:
    inbox = _OutInbox()
    retry = asyncio.Event()

    async def sleep(secs: float) -> None:
        # The sender's wait before it tries the inbox again ends when the test says.
        await retry.wait()
        retry.clear()

    source = _source(paths, inbox)
    source._sleep = sleep
    asked = [0]
    wait_room = source.wait_room

    async def counted(row_id: str, timeout: float) -> bool:
        asked[0] += 1
        return await wait_room(row_id, timeout)

    source.wait_room = counted  # type: ignore[method-assign]
    try:
        async with _daemon(monkeypatch, paths, **_push(paths)), AsyncExitStack() as stack:
            await _kiro_cli_stub(stack, paths)
            row_id = await _subscribe(source)
            _happen(paths, "e1")
            await async_wait_until(inbox.tried.is_set, describe=lambda: "no send began")
            _happen(paths, "e2")
            _happen(paths, "e3")
            frames = paths["work"] / "frames.jsonl"
            await async_wait_until(
                lambda: sum(
                    1 for f in _jsonl(frames) if f.get("method") == "notifications/events/event"
                )
                >= 3,
                describe=lambda: "the server did not push all three",
            )
            # e2 waits for room (e1's ask was the first): the sender's signal wakes it.
            await async_wait_until(
                lambda: asked[0] >= 2, describe=lambda: f"asked {asked[0]} times"
            )
            # e1 is owed: e2 and e3 wait on the stream, not in the outbox.
            assert source._events.outbox_size(row_id) == 1
            inbox.out = False
            retry.set()
            for event_id in ("e1", "e2", "e3"):
                await _arrives(inbox, row_id, event_id)
    finally:
        inbox.out = False
        retry.set()
        await _close(source)
    assert inbox.sends == 3
