"""Characterization: the channel host events shim cases the matrix found unpinned.

Event-routing plan, Phase 0, matrix ``inbound.md`` section CH. Each test pins what
``main`` does today for one row (its id opens the docstring), so the Phase 2b
adapter keeps the same acknowledgement and hold answers. The server is never
started: the host's ``ServerProcess`` is marked ready by hand and the poll client
is a stand-in.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import bot_messaging, deliver, settings, shim
from kiro_crew.channel_host.host import ChannelHost
from kiro_crew.channel_host.routing import Routes


def _event(cursor: int) -> dict[str, Any]:
    return {
        "eventId": f"chat:bot-main:{cursor}",
        "name": "message.received",
        "timestamp": "2026-12-14T00:00:00Z",
        "cursor": str(cursor),
        "data": {
            "channel_type": "chat",
            "conversation_id": "C1",
            "thread_id": "",
            "message_id": f"m{cursor}",
            "user_id": "U1",
            "text": f"hello {cursor}",
        },
    }


class _Killed(Exception):
    """The process dies: nothing after the raise runs."""


def _shim(store: shim.CursorStore, take: Any) -> shim.EventsShim:
    return shim.EventsShim("chat", "momo", lambda: "http://127.0.0.1:1/mcp", "k", store, take)


def _server_entry() -> dict[str, Any]:
    return {
        "command": [sys.executable, "-m", "kirocrew_channel_chat"],
        "env": {"CHAT_API_BASE": "http://127.0.0.1:9/api", "CHAT_BOT_TOKEN": "secret://chat-bot"},
        "account": "bot-main",
        "bots": {"momo": {"session": "dashboard:chat-1-a", "allow_senders": ["U1"]}},
    }


@pytest.mark.asyncio
async def test_an_open_streams_from_the_saved_cursor_with_a_fifteen_second_heartbeat(
    tmp_path: Path,
) -> None:
    """CH-02: a read is ``events/stream`` for ``message.received`` from the saved
    cursor, asking a 15 s heartbeat; three missed ones (45 s) end it as dead."""
    asked: list[tuple[str, dict[str, Any], float]] = []

    class Client:
        @contextlib.asynccontextmanager
        async def stream(self, method: str, params: dict[str, Any], idle: Any) -> Any:
            asked.append((method, params, idle()))

            async def frames() -> Any:
                yield {"id": 1, "result": {"resultType": "complete"}}

            yield frames()

    async def take(event: dict[str, Any]) -> bool:
        return True

    store = shim.CursorStore(tmp_path / "c.json")
    store.save("momo", "41")
    s = _shim(store, take)
    assert await s._stream(Client()) is True
    assert asked == [
        (
            "events/stream",
            {"name": "message.received", "cursor": "41", "heartbeatMs": 15_000},
            45.0,
        )
    ]


@pytest.mark.asyncio
async def test_a_page_cursor_past_its_last_event_is_saved(tmp_path: Path) -> None:
    """CH-05: a page cursor beyond its last event (events this bot may not see) is
    taken and saved, so the next poll starts past them."""
    store = shim.CursorStore(tmp_path / "c.json")

    async def take(event: dict[str, Any]) -> bool:
        return True

    s = _shim(store, take)
    assert await s._take({"events": [_event(1)], "cursor": "7"}) is True
    assert s.cursor == "7" and store.load("momo") == "7"


@pytest.mark.asyncio
async def test_a_crash_between_delivery_and_save_redelivers_that_event_once(
    tmp_path: Path,
) -> None:
    """CH-24: a shim that dies after an event was taken but before its cursor was
    saved resumes from the stored cursor, so that one event comes once more and
    the events before it do not."""
    store = shim.CursorStore(tmp_path / "c.json")
    log: list[str] = []
    crash = {"on": "chat:bot-main:2"}

    async def take(event: dict[str, Any]) -> bool:
        log.append(event["eventId"])
        if event["eventId"] == crash["on"]:
            crash["on"] = ""
            raise _Killed("killed before the cursor was saved")
        return True

    first = _shim(store, take)
    with pytest.raises(_Killed):
        await first._take({"events": [_event(1), _event(2), _event(3)], "cursor": "3"})
    assert store.load("momo") == "1"
    # The restarted shim: fresh eventId memory, cursor read back from disk.
    second = _shim(store, take)
    second.cursor = store.load("momo")
    # The server keeps every event past the cursor the bot polls with.
    assert await second._take({"events": [_event(2), _event(3)], "cursor": "3"}) is True
    assert log == [
        "chat:bot-main:1",
        "chat:bot-main:2",
        "chat:bot-main:2",
        "chat:bot-main:3",
    ]
    assert store.load("momo") == "3"


def _routed_host(tmp_path: Path, delivered: list[str]) -> ChannelHost:
    spec = bot_messaging.server_spec(
        sys.executable, {"momo": "dashboard:dm-Momo", "rusty": "dashboard:dm-Rusty"}
    )

    async def inner(server: str, bot: str, session_key: str, event: dict[str, Any]) -> bool:
        delivered.append(bot)
        return True

    routes = Routes(tmp_path / "routes.json", lambda *a: None, lambda slug: slug)  # type: ignore[arg-type]
    return ChannelHost([spec], tmp_path, inner, dict, routed={bot_messaging.SERVER: routes})


@pytest.mark.asyncio
async def test_a_respawned_server_holds_events_until_its_posting_is_pushed(
    tmp_path: Path,
) -> None:
    """CH-31: on a routed server that is up but has not taken the bot's posting
    decision for this start, an event is held (False), not handed on or dropped."""
    delivered: list[str] = []
    host = _routed_host(tmp_path, delivered)
    server = host.server(bot_messaging.SERVER)
    assert server is not None
    server.ready.set()
    server.posted = {}
    deliver_for = host.deliveries[bot_messaging.SERVER].deliver
    ev = {
        "eventId": "bot-messaging:default:1",
        "name": "message.received",
        "cursor": "1",
        "data": {"conversation_id": "alpha", "message_id": "1", "user_id": "owner", "text": "t"},
    }
    assert await deliver_for("rusty", "dashboard:Rusty-alpha", ev) is False
    assert delivered == []
    server.posted = {"rusty": server.starts}
    assert await deliver_for("rusty", "dashboard:Rusty-alpha", ev) is True
    assert delivered == ["rusty"]


@pytest.mark.asyncio
async def test_a_deleted_bot_chat_holds_its_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """CH-33: a Slack v2 Bot whose chat was closed or deleted is not reopened: the
    message is held (False) and the shim keeps its cursor.

    Finding (inferred row confirmed in part): the host's entries are a start-time
    snapshot (``boot.host_entries``), so a removed entry keeps its shim until a
    restart; until then each message for the gone chat is held, never dropped.
    """
    from kiro_crew.dashboard import channel_slots, chat_persistence

    async def never(*a: Any, **k: Any) -> Any:
        raise AssertionError("a closed chat is never rehydrated")

    monkeypatch.setattr(channel_slots, "slot_closed_since", lambda state, key, since: True)
    monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", never)
    state = SimpleNamespace(get_slot=lambda key: None, is_yolo_active=lambda: False)
    assert await deliver.deliver_to_session(lambda: state, "dashboard:gone-bot", "hi") is False


@pytest.mark.asyncio
async def test_a_delivery_that_raises_is_left_unacked(tmp_path: Path) -> None:
    """CH-42: a message whose delivery raises is answered False (held, tried again),
    so the shim keeps its cursor before it."""

    async def inner(*args: Any) -> Any:
        raise RuntimeError("delivery broke")

    spec = settings.parse_server("chat", _server_entry())
    assert spec is not None
    host = ChannelHost([spec], tmp_path, inner, lambda env: {})
    server = host.servers[0]
    server.ready.set()
    taker = host._shim(server, "momo", "dashboard:chat-1-a")
    assert await taker.deliver(_event(1)) is False
    store = shim.CursorStore(tmp_path / "c.json")
    s = _shim(store, taker.deliver)
    assert await s._take({"events": [_event(1)], "cursor": "1"}) is False
    assert s.cursor == "0" and store.load("momo") == "0"
