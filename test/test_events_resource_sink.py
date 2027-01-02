"""The gateway's half of resource wakes through the Event service: which path is taken,
how a session becomes an address, and when a row is held with a grant."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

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
    assert await sink.through_events(_orch({}), _direct, []) is _direct
    assert await sink.through_events(_orch({"path": "x"}), _direct, []) is _direct


@pytest.mark.asyncio
async def test_a_store_that_cannot_open_keeps_the_direct_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise OSError("read-only")

    monkeypatch.setattr(sink, "LocalEvents", refuse)
    assert await sink.through_events(_orch(ENTRY), _direct, []) is _direct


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
async def test_the_configured_daily_limit_reaches_the_source_and_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0 (no limit) and a small limit both reach the source and the service on the event path."""
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    orch = _orch(ENTRY, SimpleNamespace())
    closers: list[Any] = []
    for limit in (0, 3):
        factory = await sink.through_events(orch, _direct, closers, wakes_per_day=limit)
        service = SimpleNamespace(
            subscription=lambda *_a: None, paused=lambda *_a: False, started=False
        )
        factory(service)
        assert service.wakes_per_day == limit
        assert closers[-1]._limit == limit
    for source in closers:
        await source.close()
    await asyncio.gather(*orch._background_tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 3])
async def test_pause_notice_uses_the_live_daily_limit(tmp_path: Path, limit: int) -> None:
    slot = SimpleNamespace(
        key=CHAT.tab,
        is_closing=False,
        append=Mock(),
        _disk_meta_key=CHAT.history,
        _disk_meta_created_at=CHAT.born,
    )
    state = SimpleNamespace(get_slot=lambda key: slot if key == CHAT.tab else None, notify=Mock())
    meta = SimpleNamespace(id="rs1", to=CHAT.inbox)
    service = SimpleNamespace(
        subscription=lambda *_: meta,
        paused=lambda *_: False,
        charge_wake=AsyncMock(return_value=(0, meta)),
        note_budget_reported=AsyncMock(return_value=True),
    )
    events = LocalEvents(tmp_path / "events.db", sink.ChatInbox(lambda: None))
    source = sink.build_source(service, lambda: state, lambda: None, events=events, wakes_per_day=2)
    try:
        sub = source._subscription(meta.id, "dashboard:tab-1", CHAT.inbox, "files", "file:///a")
        events.put(subscription=sub)
        events.set_state(meta.id, {"owed": True, "due": 0})
        source.set_timing(0, limit)
        await source._fire(meta.id)

        assert service.charge_wake.await_args.kwargs["limit"] == limit
        note = state.notify.call_args
        row = slot.append.call_args
        assert f"{limit} wakes for" in note.args[2]
        assert row.args[1] == note.args[2]
        assert note.kwargs["i18n"]["params"]["limit"] == limit
        assert row.kwargs["meta"]["notice_args"]["limit"] == limit
    finally:
        await source.close()


@pytest.mark.asyncio
async def test_the_own_chat_answers_this_another_or_cannot_tell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_utils, resource_wakes
    from kiro_crew.events.resource_source import OTHER, THIS, UNKNOWN
    from kiro_crew.scheduling import chat_wakes

    slot = SimpleNamespace(key="tab-1", is_closing=False, session_key="dashboard:tab-1")
    shown = {"chat": CHAT}

    async def resolve(self: Any, _state: Any, _key: str) -> Any:
        return slot

    monkeypatch.setattr(resource_wakes.ResourceWakeDispatcher, "_resolve_slot", resolve)
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda _slot: shown["chat"])
    monkeypatch.setattr(chat_utils, "effective_session_key", lambda s: s.session_key)
    paused: list[tuple] = []

    async def report(self: Any, *args: Any) -> bool:
        paused.append(args[2:])
        return True

    monkeypatch.setattr(resource_wakes.ResourceWakeDispatcher, "_report_budget_pause", report)
    state = SimpleNamespace(get_slot=lambda key: slot if key == "tab-1" else None)
    source = sink.build_source(
        SimpleNamespace(),
        lambda: state,
        lambda: None,
        events=LocalEvents(tmp_path / "events.db", sink.ChatInbox(lambda: None)),
    )
    where, fill = source._where, source._fill
    assert fill is not None
    key = "dashboard:tab-1"
    assert await where(key, CHAT.inbox) == THIS
    newer = Conversation("tab-1", "dashboard_tab-1", "2026-12-27T00:00:00")
    assert await where(key, newer.inbox) == OTHER  # the tab holds another conversation
    shown["chat"] = None
    assert await where(key, CHAT.inbox) == UNKNOWN  # not saved yet: it cannot tell
    shown["chat"] = CHAT
    slot.session_key = "dashboard:other"
    assert await where(key, CHAT.inbox) == OTHER  # the tab runs another session
    slot.session_key, slot.is_closing = key, True
    assert await where(key, CHAT.inbox) == UNKNOWN  # closing: never "another chat"
    slot.is_closing = False
    # A record from before: its row's address when that names the own tab, birth and
    # all; else the live own chat; else none.
    assert await fill(key, newer.inbox) == newer.inbox
    elsewhere = Conversation("workflow-1", "dashboard_tab-1", "2026-12-26T00:00:00")
    assert await fill(key, elsewhere.inbox) == CHAT.inbox
    assert await fill(key, "") == CHAT.inbox
    slot.is_closing = True
    assert await fill(key, elsewhere.inbox) is None
    await source._budget_paused(key, "files", "file:///a", "rs1", "2026-12-26", 3)
    assert paused == [((key, "files", "file:///a"), "rs1", "2026-12-26", 3)]
    await source.close()


@pytest.mark.asyncio
async def test_wakes_and_notices_look_up_the_own_chat_never_a_result_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One lookup of the own chat, the dispatcher's, for the Event path's address and
    budget notice and for the direct fallback (``slot_key=own_tab``)."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import resource_wakes

    # The published tab of the session is a workflow result tab; the switch is off live.
    monkeypatch.setattr(resource_wakes, "subagent_event_slot", lambda _key: "workflow-1")
    monkeypatch.setattr(live, "snapshot", lambda: None)
    slots = {"x": SimpleNamespace(key="x"), "workflow-1": SimpleNamespace(key="workflow-1")}
    state = SimpleNamespace(get_slot=slots.get)
    published = resource_wakes.ResourceWakeDispatcher(SimpleNamespace(), lambda: state)
    own = resource_wakes.ResourceWakeDispatcher(
        SimpleNamespace(), lambda: state, slot_key=resource_wakes.own_tab
    )
    assert (await published._resolve_slot(state, "dashboard:x")).key == "workflow-1"
    assert (await own._resolve_slot(state, "dashboard:x")).key == "x"
    assert resource_wakes.own_tab("dashboard:x") == "x"

    made: list[dict[str, Any]] = []
    real = resource_wakes.ResourceWakeDispatcher

    class Recording(real):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            made.append(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(resource_wakes, "ResourceWakeDispatcher", Recording)
    source = sink.build_source(
        SimpleNamespace(),
        lambda: state,
        lambda: None,
        events=LocalEvents(tmp_path / "events.db", sink.ChatInbox(lambda: None)),
    )
    # The address, the budget notice and the pause notice all ask this one dispatcher.
    assert len(made) == 1 and made[0]["slot_key"] is resource_wakes.own_tab
    await source.close()


@pytest.mark.parametrize(("on", "tab"), [(True, "x"), (False, "workflow-1")])
def test_the_wakes_read_the_switch_where_the_subscribe_route_does(
    monkeypatch: pytest.MonkeyPatch, on: bool, tab: str
) -> None:
    """Turned on or off live, the route's admission and the direct wakes agree: own
    chat while on, the published tab (as on main) while off."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import resource_wakes

    subs = SimpleNamespace(event_service=on)
    cfg = SimpleNamespace(mcp_gateway=SimpleNamespace(resource_subscriptions=subs))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    monkeypatch.setattr(resource_wakes, "subagent_event_slot", lambda _key: "workflow-1")
    assert resource_wakes.event_service_on() is on
    assert resource_wakes.wake_tab("dashboard:x") == tab
    dispatcher = resource_wakes.ResourceWakeDispatcher(SimpleNamespace(), lambda: None)
    assert dispatcher._slot_key("dashboard:x") == tab
    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert resource_wakes.event_service_on() is False


@pytest.mark.asyncio
async def test_the_configured_window_reaches_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configured 0 and a configured 5 both reach the source on the event path."""
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    orch = _orch(ENTRY, SimpleNamespace())
    closers: list[Any] = []
    for window in (0.0, 5.0):
        factory = await sink.through_events(orch, _direct, closers, window_secs=window)
        service = SimpleNamespace(
            subscription=lambda *_a: None, paused=lambda *_a: False, started=False
        )
        factory(service)
        assert closers[-1]._window == window
    for source in closers:
        await source.close()
    await asyncio.gather(*orch._background_tasks, return_exceptions=True)
