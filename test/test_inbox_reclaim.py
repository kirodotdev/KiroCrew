"""Inboxes of gone chats stop counting toward the account's limit.

The store's ``forget`` removes an empty inbox and refuses one in which a row waits, on the
local file and over HTTP alike; the chat wakes call it at their start and once when an inbox
is refused as full, only for a chat that is gone for good, with nothing waiting, no schedule
and no subscription.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.portable_events import store as store_mod
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.http import Remote, serve
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import Conversation

TOKENS = {"a" * 40: "crew"}
EVENT = {"id": "evt_1", "type": "kiro.event.match", "data": {"text": "t"}}
ENTRY = {"path": "wakes.db", "account": "crew"}


def _chat(n: int) -> Conversation:
    return Conversation(f"tab-{n}", f"dashboard_tab-{n}", "2026-12-26T00:00:00")


@pytest.fixture
def two_inboxes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_mod, "INBOXES_MAX", 2)


def _forget_cases(port: Any) -> None:
    first = port.ensure(key="one")["address"]
    busy = port.ensure(key="two")["address"]
    with pytest.raises(Fault) as full:
        port.ensure(key="three")
    assert full.value.code == "full"
    port.send(address=busy, event=EVENT)
    with pytest.raises(Fault) as waiting:
        port.forget(address=busy)
    assert waiting.value.code == "busy"
    port.forget(address=first)
    assert port.ensure(key="three")["address"]


def test_forget_frees_an_empty_inbox_and_refuses_a_busy_one(
    tmp_path: Path, two_inboxes: None
) -> None:
    _forget_cases(SqliteStore(tmp_path / "inbox.db").for_account("crew"))


def test_forget_works_the_same_over_http(tmp_path: Path, two_inboxes: None) -> None:
    server = serve(0, SqliteStore(tmp_path / "inbox.db"), TOKENS)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        _forget_cases(Remote(f"http://127.0.0.1:{server.server_port}", "a" * 40))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class Taken:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        self.events.append(message.event)
        return None


@pytest.mark.asyncio
async def test_a_full_account_frees_the_inboxes_of_gone_chats_and_the_next_wake_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_inboxes: None
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    taken = Taken()
    monkeypatch.setattr(inbox_worker, "_receive", taken.receive)
    alive = {_chat(2)}
    monkeypatch.setattr(chat_wakes, "_is_gone", lambda _state, chat, _late: chat not in alive)
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()
    try:
        port = wakes._open()
        port.ensure(key=_chat(1).inbox)  # a chat that was deleted
        port.ensure(key=_chat(2).inbox)  # a chat that still exists
        await wakes.send(_chat(3), {**EVENT, "id": "evt_3"})
        keys = {box["key"] for box in port.backlog()["inboxes"]}
        assert keys == {_chat(2).inbox, _chat(3).inbox}
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_gone_chat_with_a_waiting_row_keeps_its_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, two_inboxes: None
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(chat_wakes, "_is_gone", lambda *_a: True)
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()
    try:
        await wakes.stop()  # no reader takes what is sent below
        port = wakes._open()
        for n in (1, 2):
            address = port.ensure(key=_chat(n).inbox)["address"]
            port.send(address=address, event={**EVENT, "id": f"evt_{n}"})
        assert await wakes.reclaim() == 0
        assert len(port.backlog()["inboxes"]) == 2
    finally:
        await wakes.stop()
