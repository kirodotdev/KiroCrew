"""The host's events shim on Bot messaging's push stream (``events/stream``).

Against the real server process, as the gateway runs it: what waits before the first
open arrives once, a held message comes again and no heartbeat moves the saved cursor
past it, and a server killed mid-delivery loses nothing. One case drives the shim with
a stand-in client to show that a stream which closes without its final result is
opened again from the saved cursor.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from test_channel_bot_messaging_e2e import Mcp, _channel, _start, _stop

from kiro_crew.channel_host import shim
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.xdist_group("bot_messaging_server")


class Server:
    def __init__(self, state: Path) -> None:
        self.state = state
        self.proc, self.url = _start(state)

    def restart_after_kill(self) -> None:
        """``kill -9``, then a new start on the same store (a new port)."""
        self.proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows
        self.proc.wait(FALLBACK_TIMEOUT_SECS)
        self.proc, self.url = _start(self.state)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    (tmp_path / "srv").mkdir()
    s = Server(tmp_path / "srv")
    try:
        yield s
    finally:
        _stop(s.proc)


def _shim(server: Server, store: shim.CursorStore, deliver: Any) -> shim.EventsShim:
    return shim.EventsShim(
        "bot-messaging", "momo", lambda: server.url, "ev-momo", store, deliver, push=True
    )


async def _post(server: Server, conversation: str, text: str) -> None:
    def post() -> None:
        Mcp(server.url, "ui-key").invoke(
            "post_as_person", person="zezhen", conversation=conversation, text=text
        )

    await asyncio.to_thread(post)


def _texts(got: list[dict[str, Any]]) -> list[str]:
    return [e["data"]["text"] for e in got if e["data"].get("kind") == "message"]


@pytest.mark.asyncio
async def test_a_message_posted_before_the_first_open_arrives_once(
    server: Server, tmp_path: Path
) -> None:
    await asyncio.to_thread(_channel, server.url, "first")
    await _post(server, "first", "waiting")
    got: list[dict[str, Any]] = []

    async def deliver(event: dict[str, Any]) -> bool:
        got.append(event)
        return True

    store = shim.CursorStore(tmp_path / "cursors.json")
    task = asyncio.create_task(_shim(server, store, deliver).run())
    try:
        await async_wait_until(lambda: _texts(got) == ["waiting"])
        await _post(server, "first", "next")
        await async_wait_until(lambda: _texts(got) == ["waiting", "next"])
        # Saved right after the delivery took it.
        await async_wait_until(lambda: store.load("momo") == got[-1]["cursor"])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_held_message_comes_again_and_no_heartbeat_saves_past_it(
    server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The server's shortest heartbeat, so one would come while the message is held.
    monkeypatch.setattr(shim, "HEARTBEAT_MS", 1_000)  # flake-ok: a protocol interval, not a wait
    await asyncio.to_thread(_channel, server.url, "held")
    release = asyncio.Event()
    refused: list[str] = []
    got: list[dict[str, Any]] = []

    async def deliver(event: dict[str, Any]) -> bool:
        if event["data"].get("text") == "hold" and not release.is_set():
            refused.append(event["cursor"])
            return False
        got.append(event)
        return True

    store = shim.CursorStore(tmp_path / "cursors.json")
    task = asyncio.create_task(_shim(server, store, deliver).run())
    try:
        await async_wait_until(lambda: len(got) >= 3)  # the joins
        await _post(server, "held", "hold")
        await _post(server, "held", "after")
        await async_wait_until(lambda: len(refused) >= 3)
        held = int(refused[0])
        assert int(store.load("momo")) < held
        release.set()
        await async_wait_until(lambda: _texts(got) == ["hold", "after"])
        await async_wait_until(lambda: int(store.load("momo")) > held)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_server_killed_mid_delivery_loses_and_doubles_nothing(
    server: Server, tmp_path: Path
) -> None:
    await asyncio.to_thread(_channel, server.url, "kill")
    in_delivery = asyncio.Event()
    go_on = asyncio.Event()
    got: list[dict[str, Any]] = []

    async def deliver(event: dict[str, Any]) -> bool:
        if event["data"].get("text") == "m1" and not go_on.is_set():
            in_delivery.set()
            await go_on.wait()
        got.append(event)
        return True

    store = shim.CursorStore(tmp_path / "cursors.json")
    task = asyncio.create_task(_shim(server, store, deliver).run())
    try:
        await _post(server, "kill", "m1")
        await asyncio.wait_for(in_delivery.wait(), FALLBACK_TIMEOUT_SECS)
        await asyncio.to_thread(server.restart_after_kill)
        go_on.set()
        await _post(server, "kill", "m2")
        await async_wait_until(lambda: "m2" in _texts(got))
        assert _texts(got) == ["m1", "m2"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_host_killed_mid_delivery_gets_the_message_on_its_next_start(
    server: Server, tmp_path: Path
) -> None:
    await asyncio.to_thread(_channel, server.url, "host")
    in_delivery = asyncio.Event()
    first: list[str] = []
    second: list[dict[str, Any]] = []

    async def stuck(event: dict[str, Any]) -> bool:
        if event["data"].get("text") == "m1":
            in_delivery.set()
            await asyncio.Event().wait()  # the host dies here, before the cursor is saved
        first.append(event["data"]["text"])
        return True

    async def deliver(event: dict[str, Any]) -> bool:
        second.append(event)
        return True

    store = shim.CursorStore(tmp_path / "cursors.json")
    task = asyncio.create_task(_shim(server, store, stuck).run())
    await _post(server, "host", "m1")
    await asyncio.wait_for(in_delivery.wait(), FALLBACK_TIMEOUT_SECS)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    task = asyncio.create_task(_shim(server, store, deliver).run())
    try:
        await _post(server, "host", "m2")
        await async_wait_until(lambda: "m2" in _texts(second))
        assert _texts(second) == ["m1", "m2"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class _ClosingClient:
    """A client whose streams end without a final result, as a dropped one does."""

    def __init__(self, pages: list[list[dict[str, Any]]]) -> None:
        self.pages = pages
        self.opened: list[str] = []

    async def __aenter__(self) -> "_ClosingClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    @contextlib.asynccontextmanager
    async def stream(self, method: str, params: dict[str, Any], idle: Any) -> AsyncIterator[Any]:
        self.opened.append(params["cursor"])
        frames = self.pages.pop(0) if self.pages else None

        async def gen() -> AsyncIterator[dict[str, Any]]:
            if frames is None:
                await asyncio.Event().wait()
            for f in frames or []:
                yield f

        yield gen()


def _event(cursor: int) -> dict[str, Any]:
    data = {k: "x" for k in ("channel_type", "conversation_id", "message_id", "user_id")}
    return {
        "jsonrpc": "2.0",
        "method": "notifications/events/event",
        "params": {
            "eventId": f"e{cursor}",
            "name": "message.received",
            "timestamp": "2026-12-26T00:00:00Z",
            "data": {**data, "text": f"t{cursor}"},
            "cursor": str(cursor),
            "_meta": {"io.modelcontextprotocol/subscriptionId": 1},
        },
    }


@pytest.mark.asyncio
async def test_a_stream_that_just_closes_is_opened_again_from_the_saved_cursor(
    tmp_path: Path,
) -> None:
    active = {"jsonrpc": "2.0", "method": "notifications/events/active", "params": {"cursor": "0"}}
    client = _ClosingClient([[active, _event(1)], [_event(2)]])
    got: list[str] = []

    async def deliver(event: dict[str, Any]) -> bool:
        got.append(event["data"]["text"])
        return True

    store = shim.CursorStore(tmp_path / "cursors.json")
    s = shim.EventsShim("bot-messaging", "momo", lambda: "", "k", store, deliver, push=True)
    s._connect = lambda: client  # type: ignore[method-assign]
    task = asyncio.create_task(s.run())
    try:
        await async_wait_until(lambda: len(client.opened) == 3)
        assert client.opened == ["0", "1", "2"]
        assert got == ["t1", "t2"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
