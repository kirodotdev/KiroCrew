"""Bot messaging on the channel host: what a deleted Bot leaves behind.

A deleted Bot loses its keys, its queued events and its channel seats at once,
and a write cancelled under it cannot undo another Bot's. The real server runs in
``test_channel_host_bot_messaging_gateway.py``; here it is stubbed.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import bot_messaging
from kiro_crew.channel_host.routing import Delivery, Routes
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


def _event(channel: str, n: int) -> dict[str, Any]:
    return {
        "eventId": f"bot-messaging:default:{n}",
        "name": "message.received",
        "cursor": str(n),
        "data": {"conversation_id": channel, "message_id": str(n), "user_id": "owner", "text": "t"},
    }


@pytest.mark.asyncio
async def test_a_bot_deleted_while_its_add_resolves_gets_no_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = bot_messaging.BotMessaging(Path("/nonexistent-root"), bot_messaging.Install())
    server = SimpleNamespace(action_keys={}, starts=0)
    added: list[str] = []

    def lookup(cfg: Any, name: str) -> str:
        # The Bot is deleted while its chat is looked up in a worker thread.
        chat.deleted["scout"] = chat.deleted.get("scout", 0) + 1
        return "dashboard:scout"

    monkeypatch.setattr(bot_messaging, "_bot_chat_session", lookup)
    chat.host = SimpleNamespace(
        server=lambda name: server, add_bot=lambda name, bot: added.append(bot.name) or True
    )
    with pytest.raises(OSError, match="deleted"):
        await chat.ensure_bot("scout", "Scout")
    assert added == [] and "scout" not in chat.bots


def _routed_host(tmp_path: Path, delivered: list[str]) -> Any:
    from kiro_crew.channel_host.host import ChannelHost

    spec = bot_messaging.server_spec(
        sys.executable, {"momo": "dashboard:dm-Momo", "rusty": "dashboard:dm-Rusty"}
    )

    async def deliver(server: str, bot: str, session_key: str, event: dict[str, Any]) -> bool:
        delivered.append(bot)
        return True

    routes = Routes(tmp_path / "routes.json", lambda *a: None, lambda slug: slug)  # type: ignore[arg-type]
    return ChannelHost([spec], tmp_path, deliver, dict, routed={bot_messaging.SERVER: routes})


@pytest.mark.asyncio
async def test_a_deleted_bot_s_queued_events_are_dropped_not_retried(tmp_path: Path) -> None:
    from kiro_crew.channel_host.host import DROPPED

    delivered: list[str] = []
    host = _routed_host(tmp_path, delivered)
    server = host.server(bot_messaging.SERVER)
    server.ready.set()
    server.posted = {"momo": server.starts, "rusty": server.starts}
    await server.remove_bot("momo")
    server.ready.set()  # the restarted server is up again
    deliver = host.deliveries[bot_messaging.SERVER].deliver
    assert await deliver("momo", "dashboard:Momo-alpha", _event("alpha", 1)) is DROPPED
    assert await deliver("rusty", "dashboard:Rusty-alpha", _event("alpha", 2)) is True
    assert delivered == ["rusty"]


@pytest.mark.asyncio
async def test_a_key_file_that_cannot_be_removed_still_retires_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _routed_host(tmp_path, [])
    server = host.server(bot_messaging.SERVER)
    stopped: list[Any] = []
    server.proc = SimpleNamespace(returncode=None, pid=UNALLOCATABLE_PID)

    async def reap(proc: Any) -> None:
        stopped.append(proc)
        proc.returncode = -15

    monkeypatch.setattr(server, "_reap", reap)

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", refuse)
    before = server.keys_version
    await server.remove_bot("momo")
    assert stopped == [server.proc] and server.keys_version == before + 1
    assert "momo" not in server.event_keys and "momo" not in server.action_keys


@pytest.mark.asyncio
async def test_a_cancelled_queue_write_cannot_land_over_a_later_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removed Bot's shim cancelled mid-write: the next write still ends up on disk."""
    import threading

    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.channel_host import routing

    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def held_first(path: Path, text: str, **kw: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            started.set()
            release.wait(FALLBACK_TIMEOUT_SECS)  # still writing when the cancel lands
        atomic_write(path, text, **kw)

    monkeypatch.setattr(routing, "atomic_write", held_first)

    async def deliver(bot: str, key: str, event: dict[str, Any]) -> bool:
        return False

    queue = Delivery(tmp_path / "queue.json", deliver)
    a = {"bot": "momo", "event": _event("alpha", 1), "queued_at": 0}
    b = {"bot": "rusty", "event": _event("beta", 2), "queued_at": 0}
    one = asyncio.create_task(queue._commit(("s-momo", a)))
    await async_wait_until(started.is_set)
    one.cancel()
    two = asyncio.create_task(queue._commit(("s-rusty", b)))
    for _ in range(5):
        await asyncio.sleep(0)  # the later write is waiting on the save lock
    assert not two.done()
    release.set()
    await two
    with pytest.raises(asyncio.CancelledError):
        await one
    on_disk = json.loads((tmp_path / "queue.json").read_text())
    assert on_disk.get("s-rusty") == [b]
    assert on_disk.get("s-momo") == [a] and queue.queues["s-momo"] == [a]


@pytest.mark.asyncio
async def test_a_deleted_bot_leaves_its_channels_and_its_keys_go() -> None:
    chat = bot_messaging.BotMessaging(Path("/nonexistent-root"), bot_messaging.Install())
    chat.bots = {"momo": "Momo", "rusty": "Rusty"}
    calls: list[tuple[str, dict[str, Any]]] = []
    removed: list[str] = []

    async def call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        calls.append((tool, args))
        members = [{"id": "owner", "kind": "person"}, {"id": "momo", "kind": "bot"}]
        members.append({"id": "rusty", "kind": "bot"})
        return {"channels": [{"id": "alpha", "members": members}]}

    async def remove_bot(server: str, bot: str) -> None:
        removed.append(bot)

    async def refreshed() -> dict[str, list[str]]:
        return {}

    chat.call = call  # type: ignore[method-assign]
    chat.refresh_members = refreshed  # type: ignore[method-assign]
    chat.running = lambda: True  # type: ignore[method-assign]
    chat.host = SimpleNamespace(remove_bot=remove_bot)
    await chat.forget_bot("momo")
    assert ("remove_member", {"conversation": "alpha", "member": "momo"}) in calls
    assert not any(a.get("member") == "rusty" for t, a in calls if t == "remove_member")
    assert removed == ["momo"]
