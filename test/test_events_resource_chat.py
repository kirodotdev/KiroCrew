"""End to end: a resource change comes back as one wake in the chat that subscribed.

The real Event store, the real chat wakes and their inbox, and today's wake text; only the
holder service and the chat's turn are stand-ins.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard import resource_event_sink as sink
from kiro_crew.events.api import TYPE_MATCH
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.resource_source import THIS, ResourceSource
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
SESSION = "dashboard:tab-1"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Chat:
    def __init__(self) -> None:
        self.taken: list[dict[str, Any]] = []
        self.answer: NotNow | None = None

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        if self.answer is not None:
            return self.answer
        self.taken.append({"event": message.event, "delivery_id": message.delivery_id, **kw})
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


class Holders:
    def __init__(self) -> None:
        self.held: dict[tuple[str, str, str], SimpleNamespace] = {}
        self.paused_servers: set[str] = set()

    def subscription(self, session_key: str, server: str, uri: str) -> Any:
        return self.held.get((session_key, server, uri))

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        return server in self.paused_servers

    def records(self, session_key: str = "") -> list[Any]:
        return []

    async def charge_wake(self, *a: Any, **k: Any) -> Optional[tuple[int, Any]]:
        return 1, self.held[(a[0], a[1], a[2])]

    async def bind_address(self, *a: Any) -> Optional[str]:
        return a[4]


def _orch() -> Any:
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    return SimpleNamespace(dashboard_state=state)


async def _start(home: Path, holders: Holders, wakes: ChatWakes) -> ResourceSource:
    async def where(_session_key: str, _to: str) -> str:
        return THIS

    inbox = sink.ChatInbox(lambda: wakes)
    source = ResourceSource(
        LocalEvents(sink.store_path(home), inbox),
        holders,
        where,
        build_event=sink.signed_event,
        async_send=inbox,
        # The 60 s fold is pinned in test_events_resource_source.py.
        window_secs=0.0,
    )
    await source.start()
    return source


async def _hold(
    source: ResourceSource, holders: Holders, server: str, uri: str, sub_id: str
) -> None:
    said = sink._said(server, sub_id, uri, "read it")
    grant = wake_rights.sign_grant(CHAT.inbox, sub_id, said, follows=True)
    # The right is the subscription's own; the row comes with the first update.
    holders.held[(SESSION, server, uri)] = SimpleNamespace(
        id=sub_id, instruction="read it", grant=grant, to=CHAT.inbox
    )


async def _taken(chat: Chat, n: int) -> None:
    await async_wait_until(lambda: len(chat.taken) >= n, describe=lambda: f"{chat.taken}")


def _update(server: str, uri: str, **kw: Any) -> SimpleNamespace:
    fields = {"kind": "updated", "session_key": SESSION, "server": server, "uri": uri, "text": ""}
    return SimpleNamespace(**{**fields, "reason": "", "notify": True, **kw})


@pytest.mark.asyncio
async def test_a_change_wakes_the_chat_once_in_its_own_mode(home: Path, chat: Chat) -> None:
    holders = Holders()
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    source = await _start(home, holders, wakes)
    try:
        await _hold(source, holders, "files", "file:///a", "rs1")
        source.handle(_update("files", "file:///a"))
        await _taken(chat, 1)
        taken = chat.taken[0]
        assert taken["event"]["id"] == "evt_rs1_1"
        assert taken["event"]["type"] == TYPE_MATCH
        assert "file:///a" in taken["own_text"] and "read it" in taken["own_text"]
        # A wake that shows only the URI keeps the chat's mode, as today.
        assert taken["crew"] is True and taken["signed"] is True
        # The server's own words never do.
        source.handle(_update("files", "file:///a", text="the server says hi"))
        await _taken(chat, 2)
        assert chat.taken[1]["crew"] is False
        assert len(chat.taken) == 2
    finally:
        await source.close()
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_waiting_in_the_inbox_survives_a_restart(home: Path, chat: Chat) -> None:
    holders = Holders()
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    source = await _start(home, holders, wakes)
    await _hold(source, holders, "files", "file:///a", "rs1")
    # The gateway is stopping: the wake is stored, and no reader takes it before the end.
    wakes._stopping = True
    source.handle(_update("files", "file:///a"))
    await async_wait_until(lambda: (source._events.get("rs1") or {}).get("cursor"), off_loop=True)
    await source.close()
    await wakes.stop()
    assert chat.taken == []
    # The gateway comes back: the stored wake comes, once.
    again = build(_orch(), ENTRY)
    await again.start()
    later = await _start(home, holders, again)
    try:
        await _taken(chat, 1)
        assert [t["event"]["id"] for t in chat.taken] == ["evt_rs1_1"]
    finally:
        await later.close()
        await again.stop()


@pytest.mark.asyncio
async def test_one_broken_server_stops_only_its_own_rows(home: Path, chat: Chat) -> None:
    holders = Holders()
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    source = await _start(home, holders, wakes)
    try:
        for server, uri, sub in (
            ("files", "file:///a", "rs1"),
            ("docs", "doc://1", "rs2"),
            ("tickets", "t://9", "rs3"),
        ):
            await _hold(source, holders, server, uri, sub)
        holders.paused_servers.add("docs")
        source.handle(_update("docs", "doc://1", kind="paused", reason="the server is gone"))
        for server, uri in (("files", "file:///a"), ("docs", "doc://1"), ("tickets", "t://9")):
            source.handle(_update(server, uri))

        # Wakes that waited together come in one turn of the chat's own (``wake_batch``).
        def ids() -> list[str]:
            return sorted(i for t in chat.taken for i in t.get("turn_ids") or [t["delivery_id"]])

        await async_wait_until(lambda: len(ids()) >= 2, describe=lambda: f"{chat.taken}")
        assert ids() == ["evt_rs1_1", "evt_rs3_1"]
        assert (await asyncio.to_thread(source._events.get, "rs2"))["health"] == "retrying"
    finally:
        await source.close()
        await wakes.stop()


@pytest.mark.parametrize(
    ("stored", "on"), [(True, True), (False, False), ("true", False), (None, False)]
)
def test_the_switch_is_read_from_the_config(stored: Any, on: bool) -> None:
    from kiro_crew.config.section_builders import _build_mcp_gateway_config

    data = {"resource_subscriptions": {"enabled": True}}
    if stored is not None:
        data["resource_subscriptions"]["event_service"] = stored
    assert _build_mcp_gateway_config(data).resource_subscriptions.event_service is on


@pytest.mark.asyncio
async def test_the_inbox_cleanup_deletes_nothing_while_the_subscriptions_cannot_tell() -> None:
    """``addresses()`` answered None (holders not loaded, or a record not filled yet):
    the cleanup runs later and never deletes an inbox a subscription still needs."""

    class CannotTell:
        async def addresses(self) -> None:
            return None

    orch = _orch()
    orch.dashboard_state._resource_events = CannotTell()
    wakes = build(orch, ENTRY)
    wakes.cron = object()  # type: ignore[assignment]

    def never_opened() -> Any:
        raise AssertionError("the inbox store was opened")

    wakes._open = never_opened  # type: ignore[method-assign]
    assert await wakes.reader.reclaim() == 0
