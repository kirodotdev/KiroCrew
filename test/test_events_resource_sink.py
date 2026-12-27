"""The gateway's half of resource wakes through the Event service: which path is taken,
how a session becomes an address, and when a row is held with a grant."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import resource_event_sink as sink
from kiro_crew.events.local import LocalEvents
from kiro_crew.scheduling.chat_wakes import Conversation

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}


def _orch(entry: Any, state: Any = None) -> Any:
    cfg = SimpleNamespace(channel_servers=SimpleNamespace(wakes=entry))
    return SimpleNamespace(_cfg=cfg, dashboard_state=state, _background_tasks=set())


def _direct(service: Any) -> Any:
    return "direct"


@pytest.mark.asyncio
async def test_without_a_usable_chat_inbox_the_wakes_go_straight_into_the_chat() -> None:
    assert (await sink.through_events(_orch({}), _direct, []))(None) == "direct"
    assert (await sink.through_events(_orch({"path": "x"}), _direct, []))(None) == "direct"


@pytest.mark.asyncio
async def test_a_store_that_cannot_open_keeps_the_direct_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise OSError("read-only")

    monkeypatch.setattr(sink, "LocalEvents", refuse)
    assert (await sink.through_events(_orch(ENTRY), _direct, []))(None) == "direct"


@pytest.mark.asyncio
async def test_the_event_path_opens_the_store_and_starts_one_source_per_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    state = SimpleNamespace()
    orch = _orch(ENTRY, state)
    closers: list[Any] = []
    factory = await sink.through_events(orch, _direct, closers)
    assert factory is not _direct
    assert sink.store_path(tmp_path).is_file()
    service = SimpleNamespace(
        subscription=lambda *_a: None, paused=lambda *_a: False, started=False
    )
    handle = factory(service)
    assert handle == closers[0].handle
    assert state._resource_events is closers[0]
    for source in closers:
        await source.close()
    await asyncio.gather(*orch._background_tasks, return_exceptions=True)
    # No dashboard yet: the direct path for that service.
    assert (await sink.through_events(_orch(ENTRY), _direct, []))(service) == "direct"


@pytest.mark.asyncio
async def test_an_address_is_the_inbox_of_the_sessions_own_chat_never_a_result_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import channel_slots, chat_persistence, resource_wakes
    from kiro_crew.scheduling import chat_wakes

    def tab(key: str, link: str = "") -> Any:
        return SimpleNamespace(key=key, linked_session_key=link, is_closing=False)

    # A workflow result tab shares the session and is the first in slot order.
    result = tab("workflow-run1", "dashboard:tab-1")
    slots: dict[str, Any] = {"workflow-run1": result}
    closed = {"yes": False}
    reopened = tab("tab-1")

    async def rehydrate(state: Any, name: str) -> Any:
        slots[name] = reopened
        return reopened

    monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", rehydrate)
    monkeypatch.setattr(channel_slots, "slot_closed_since", lambda *_a: closed["yes"])
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox=slot.key))
    paused: list[tuple] = []

    async def report(self: Any, *args: Any) -> bool:
        paused.append(args[2:])
        return True

    monkeypatch.setattr(resource_wakes.ResourceWakeDispatcher, "_report_budget_pause", report)
    state = SimpleNamespace(get_slot=slots.get)
    source = sink.build_source(
        SimpleNamespace(),
        lambda: state,
        lambda: None,
        events=LocalEvents(tmp_path / "events.db", sink.ChatInbox(lambda: None)),
    )
    # Not open: the own chat comes back from history, never the result tab.
    assert await source._address_of("dashboard:tab-1") == "tab-1"
    # That tab runs another session now: no chat.
    reopened.linked_session_key = "dashboard:other"
    assert await source._address_of("dashboard:tab-1") is None
    # Its close is recorded: no chat, and the result tab is not used either.
    del slots["tab-1"]
    closed["yes"] = True
    assert await source._address_of("dashboard:tab-1") is None
    slots["tab-1"] = tab("tab-1")
    await source._budget_paused("dashboard:tab-1", "files", "file:///a", "rs1", "2026-12-26")
    assert paused == [(("dashboard:tab-1", "files", "file:///a"), "rs1", "2026-12-26")]
    await source.close()


@pytest.mark.asyncio
async def test_no_grant_is_written_without_the_calling_turns_own_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard import chat_utils_slots
    from kiro_crew.dashboard.handlers import automation

    put: list[Any] = []

    class Source:
        async def adopt(self, *a: Any) -> None:
            put.append({"grant": a[4], "to": a[5]})

    task = asyncio.get_running_loop().create_future()
    slot = SimpleNamespace(key="x", task=task)
    state = SimpleNamespace(
        _resource_events=Source(),
        get_slot=lambda _k: slot,
        sessions=SimpleNamespace(get_provider=lambda _k: object()),
    )
    monkeypatch.setattr(automation, "_calling_slot", lambda *_a: slot)
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 2)
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOK_SECS", 0)
    monkeypatch.setattr(chat_utils_slots, "effective_session_key", lambda _s: "dashboard:x")
    frames = {"yes": False}
    monkeypatch.setattr(open_calls, "take_open_call", lambda *_a, **_k: frames["yes"])

    async def unsaved(*_a: Any) -> None:
        return None

    monkeypatch.setattr(automation, "_conversation", unsaved)
    args = ("dashboard:x", "s", "u", "rs1", "go")
    await sink.hold_row(SimpleNamespace(), *args, (slot, task))  # no Event service
    await sink.hold_row(state, *args, None)  # no single calling turn
    await sink.hold_row(state, *args, (slot, task))  # no frame of this call
    frames["yes"] = True
    await sink.hold_row(state, *args, (slot, task))  # a chat with no saved transcript
    task.set_result(None)
    await sink.hold_row(state, *args, (slot, task))  # the turn ended
    assert put == []


@pytest.mark.asyncio
async def test_only_the_sessions_own_chat_may_subscribe(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import automation
    from kiro_crew.dashboard.handlers import resource_subscriptions as routes

    asked: list[Any] = []

    class Service:
        started = True

        async def subscribe(self, *_a: Any, **_k: Any) -> dict[str, Any]:
            asked.append("subscribe")
            return {"result": {}}

        def subscription(self, *_a: Any) -> Any:
            return SimpleNamespace(id="rs1", instruction="go", revision=7)

    async def caller(*_a: Any) -> Any:
        return "dashboard:tab-1", None

    async def hold(*a: Any) -> None:
        asked.append(("grant", a[-1]))

    calling = {"slot": SimpleNamespace(key="workflow-run1", task=None)}
    monkeypatch.setattr(routes, "_caller", caller)
    monkeypatch.setattr(routes, "_service", lambda: Service())
    monkeypatch.setattr(routes, "_switch_on", lambda: True)
    monkeypatch.setattr(automation, "_calling_slot", lambda *_a: calling["slot"])
    monkeypatch.setattr(sink, "hold_row", hold)
    app = web.Application()
    app["state"] = SimpleNamespace(_resource_events=object())

    async def call() -> dict[str, Any]:
        req = make_mocked_request("POST", "/api/resource-subscriptions", app=app)
        req.json = AsyncMock(return_value={"server": "files", "uri": "file:///a"})
        return json.loads((await routes.api_resource_subscribe(req)).text)

    got = await call()  # a result tab that shares the session
    assert got["refused"] == "no_dashboard_slot" and "'tab-1'" in got["reason"]
    assert asked == []
    calling["slot"] = SimpleNamespace(key="tab-1", task=None)
    assert (await call())["ok"] is True
    # The grant is for the revision this subscribe committed.
    assert asked == ["subscribe", ("grant", 7)]


def test_the_direct_fallback_wakes_the_own_chat_only() -> None:
    class Dispatcher:
        def handle(self, _event: Any) -> None:
            return None

    made = Dispatcher()
    wrapped = sink._own_chat(lambda _service: made.handle)
    wrapped(None)
    assert made._slot_key is sink.own_tab  # type: ignore[attr-defined]
    assert sink.own_tab("dashboard:tab-1") == "tab-1"


@pytest.mark.asyncio
async def test_no_frame_is_taken_once_the_calling_turn_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard.handlers import automation

    taken: list[Any] = []
    monkeypatch.setattr(open_calls, "take_open_call", lambda *a, **k: taken.append(a) or True)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _k: object()))
    assert not await automation._is_its_call(state, "dashboard:x", "t", {}, lambda: False)
    assert taken == []
