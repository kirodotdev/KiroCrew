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


class Holders:
    def __init__(self) -> None:
        self.held: dict[tuple[str, str, str], SimpleNamespace] = {}

    def subscription(self, session_key: str, server: str, uri: str) -> Any:
        return self.held.get((session_key, server, uri))

    def paused(self, *_a: Any) -> bool:
        return False

    async def charge_wake(self, *_a: Any, **_k: Any) -> int:
        return 1


TAB2 = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
KEY = ("dashboard:x", "files", "file:///a")


def _rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A real source and store, a fake holder service, and a state with two tabs of one
    session; the session-wide lookup always answers the second tab's chat."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard import chat_utils_slots
    from kiro_crew.dashboard.handlers import automation
    from kiro_crew.events.resource_source import ResourceSource

    chats = {"tab-1": CHAT, "tab-2": TAB2}

    async def conversation(_state: Any, slot: Any, _op: Any) -> Conversation:
        return chats[slot.key]

    monkeypatch.setattr(automation, "_conversation", conversation)
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 3)
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOK_SECS", 0)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: True)
    monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32 + label)
    monkeypatch.setattr(chat_utils_slots, "effective_session_key", lambda slot: slot.session)
    slots: dict[str, Any] = {}
    monkeypatch.setattr(
        automation,
        "_calling_slot",
        lambda _state, _key: next((t for t in slots.values() if t.running), None),
    )
    holders = Holders()

    async def lookup(_session_key: str) -> str:
        return TAB2.inbox

    source = ResourceSource(
        LocalEvents(tmp_path / "events.db", sink.ChatInbox(lambda: None)), holders, lookup
    )
    source._reconciled.set()
    state = SimpleNamespace(
        _resource_events=source,
        sessions=SimpleNamespace(get_provider=lambda _key: object()),
        get_slot=lambda key: slots.get(key),
    )
    return state, slots, holders, source


def _tab(key: str) -> Any:
    task = asyncio.get_running_loop().create_future()
    return SimpleNamespace(key=key, session="dashboard:x", task=task, running=True)


def _follows(source: Any, sub_id: str = "rs1", to: str = CHAT.inbox) -> bool:
    from kiro_crew.channel_host import wake_rights

    row = source._events.get(sub_id)
    said = sink._said("files", sub_id, "file:///a", "go")
    return wake_rights.grant_follows(row["grant"], to, sub_id, said)


@pytest.mark.asyncio
async def test_the_first_update_goes_to_the_subscribing_tab_never_the_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, slots, holders, source = _rig(tmp_path, monkeypatch)
    slots["tab-1"] = _tab("tab-1")
    binding = await sink.bind(state, *KEY, sink.calling_turn(state, "dashboard:x"))
    # The holder releases an update while the subscribe is still awaited.
    holders.held[KEY] = SimpleNamespace(id="rs1", instruction="go")
    row = await source._row_for(*KEY)
    assert row["to"] == CHAT.inbox == binding.to


@pytest.mark.asyncio
async def test_a_subscribe_with_no_chat_makes_no_row_for_any_other_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, slots, holders, source = _rig(tmp_path, monkeypatch)
    binding = await sink.bind(state, *KEY, None)  # no single tab runs the session
    assert binding.to == ""
    holders.held[KEY] = SimpleNamespace(id="rs1", instruction="go")
    assert await source._row_for(*KEY) is None
    await sink.hold_row(state, *KEY, "rs1", "go", binding)
    assert source._events.get("rs1") is None


@pytest.mark.asyncio
async def test_a_turn_that_ended_gets_its_row_and_no_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import open_calls

    state, slots, holders, source = _rig(tmp_path, monkeypatch)
    caller = slots["tab-1"] = _tab("tab-1")
    binding = await sink.bind(state, *KEY, sink.calling_turn(state, "dashboard:x"))
    holders.held[KEY] = SimpleNamespace(id="rs1", instruction="go")
    taken: list[Any] = []
    monkeypatch.setattr(open_calls, "take_open_call", lambda *a, **k: taken.append(a) or True)
    # The caller's turn ends; another tab of the session runs and has the same call open.
    caller.running = False
    caller.task.set_result(None)
    slots["tab-2"] = _tab("tab-2")
    await sink.hold_row(state, *KEY, "rs1", "go", binding)
    assert source._events.get("rs1")["to"] == CHAT.inbox
    assert _follows(source) is False
    assert taken == []  # the other turn's frame is left alone


@pytest.mark.asyncio
async def test_a_call_frame_read_late_still_gives_the_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import open_calls

    state, slots, holders, source = _rig(tmp_path, monkeypatch)
    slots["tab-1"] = _tab("tab-1")
    binding = await sink.bind(state, *KEY, sink.calling_turn(state, "dashboard:x"))
    holders.held[KEY] = SimpleNamespace(id="rs1", instruction="go")
    looks = {"n": 0}

    def take(*_a: Any, **_k: Any) -> bool:
        looks["n"] += 1
        return looks["n"] >= 2  # the frame arrives after the call

    monkeypatch.setattr(open_calls, "take_open_call", take)
    await sink.hold_row(state, *KEY, "rs1", "go", binding)
    assert _follows(source) is True


@pytest.mark.asyncio
async def test_a_re_subscribe_or_an_unsubscribe_meanwhile_wins_over_a_late_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import open_calls

    monkeypatch.setattr(open_calls, "take_open_call", lambda *_a, **_k: True)
    state, slots, holders, source = _rig(tmp_path, monkeypatch)
    first = slots["tab-1"] = _tab("tab-1")
    older = await sink.bind(state, *KEY, (first, first.task))
    holders.held[KEY] = SimpleNamespace(id="rs1", instruction="go")
    # Tab 2 subscribes the same URI again before tab 1's grant is written.
    second = slots["tab-2"] = _tab("tab-2")
    newer = await sink.bind(state, *KEY, (second, second.task))
    await sink.hold_row(state, *KEY, "rs1", "go", older)
    assert source._events.get("rs1") is None
    first.running = False
    await sink.hold_row(state, *KEY, "rs1", "go", newer)
    assert source._events.get("rs1")["to"] == TAB2.inbox
    # Unsubscribed before a late grant: the row is not made again.
    gone = await sink.bind(state, *KEY, (second, second.task))
    del holders.held[KEY]
    await source._take(
        SimpleNamespace(kind="removed", session_key=KEY[0], server=KEY[1], uri=KEY[2])
    )
    await sink.hold_row(state, *KEY, "rs1", "go", gone)
    assert source._events.get("rs1") is None


def test_a_refused_subscribe_ends_its_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def go() -> None:
        state, _slots, _holders, source = _rig(tmp_path, monkeypatch)
        binding = await sink.bind(state, *KEY, None)
        sink.unbind(state, *KEY, binding)
        assert not source.current(*KEY, binding)
        sink.unbind(SimpleNamespace(), *KEY, binding)  # Event service off: nothing to do
        assert await sink.bind(SimpleNamespace(), *KEY, None) is None

    asyncio.run(go())
