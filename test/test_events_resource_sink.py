"""The gateway's half of resource wakes through the Event service: which path is taken,
how a session becomes an address, and when a row is held with a grant."""

from __future__ import annotations

import asyncio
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
async def test_an_address_is_the_inbox_name_of_the_tab_that_runs_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import resource_wakes
    from kiro_crew.scheduling import chat_wakes

    slot = SimpleNamespace(key="tab-1")
    current = {"yes": True}

    async def resolve(self: Any, _state: Any, _key: str) -> Any:
        return slot

    monkeypatch.setattr(resource_wakes.ResourceWakeDispatcher, "_resolve_slot", resolve)
    monkeypatch.setattr(
        resource_wakes.ResourceWakeDispatcher,
        "_slot_is_current",
        staticmethod(lambda *_a: current["yes"]),
    )
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda _slot: CHAT)
    paused: list[tuple] = []

    async def report(self: Any, *args: Any) -> bool:
        paused.append(args[2:])
        return True

    monkeypatch.setattr(resource_wakes.ResourceWakeDispatcher, "_report_budget_pause", report)
    state = SimpleNamespace()
    source = sink.build_source(
        SimpleNamespace(),
        lambda: state,
        lambda: None,
        events=LocalEvents(tmp_path / "events.db", sink.ChatInbox(lambda: None)),
    )
    assert await source._address_of("dashboard:tab-1") == CHAT.inbox
    current["yes"] = False
    assert await source._address_of("dashboard:tab-1") is None
    await source._budget_paused("dashboard:tab-1", "files", "file:///a", "rs1", "2026-12-26")
    assert paused == [(("dashboard:tab-1", "files", "file:///a"), "rs1", "2026-12-26")]
    await source.close()


@pytest.mark.asyncio
async def test_no_row_is_held_without_the_event_path_or_a_calling_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard.handlers import automation

    put: list[Any] = []

    class Source:
        async def put(self, *a: Any, **k: Any) -> None:
            put.append(k)

    await sink.hold_row(SimpleNamespace(), "dashboard:x", "s", "u", "rs1", "go")
    monkeypatch.setattr(automation, "_calling_slot", lambda *_a: None)
    await sink.hold_row(
        SimpleNamespace(_resource_events=Source()), "dashboard:x", "s", "u", "rs1", "go"
    )
    slot = SimpleNamespace(running=False)
    monkeypatch.setattr(automation, "_calling_slot", lambda *_a: slot)

    async def unsaved(*_a: Any) -> None:
        return None

    monkeypatch.setattr(automation, "_conversation", unsaved)
    await sink.hold_row(
        SimpleNamespace(_resource_events=Source()), "dashboard:x", "s", "u", "rs1", "go"
    )
    assert put == []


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
