"""A gone chat: the Receiver decides, then Scheduling and Event forget its address, then
its inbox goes.

``ChatWakes.forget`` and ``McpEvents.forget`` remove only what one address has and decide
nothing; the Receiver (``WakeReceiver._forget``, ``WakeReceiver.reclaim``) asks
:mod:`kiro_crew.channel_host.chat_gone` and calls them in that order, and marks an inbox
it removed, so a send on its way does not make it again while the chat is still gone.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_schedule_wakes as schedules
from test_schedule_wakes import CHAT, ENTRY, Chat, _orch, _wakes

from kiro_crew.channel_host import chat_gone
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.mcp_event_sink import McpEvents
from kiro_crew.portable_events.api import Fault
from kiro_crew.scheduling.chat_wakes import Conversation

OTHER = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
EVENT = {"id": "evt_1", "type": "kiro.event.match", "data": {"text": "t"}}

# The schedules' own fixtures: a signing key, the data home, the chat.
key, home, chat = schedules.key, schedules.home, schedules.chat


def _keys(wakes: Any) -> set[str]:
    return {box["key"] for box in wakes._open().backlog()["inboxes"]}


@pytest.mark.asyncio
async def test_forget_removes_only_that_addresss_repeats_and_twice_removes_nothing(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        mine = await wakes.schedule(CHAT, "repeat", {"every_secs": 3600}, follows=True)
        once = await wakes.schedule(CHAT, "once", {"at_ts": time.time() + 600}, follows=True)
        theirs = await wakes.schedule(OTHER, "repeat", {"every_secs": 3600}, follows=True)
        assert await wakes.forget(CHAT.inbox) == [mine["id"]]
        assert await wakes.forget(CHAT.inbox) == []
        assert [job.id for job in wakes._jobs_of(CHAT)] == [once["id"]]
        assert [job.id for job in wakes._jobs_of(OTHER)] == [theirs["id"]]
        assert await wakes.forget("not an address") == []
    finally:
        await wakes.stop()


class Events:
    """The Event side's ``forget``, as the Receiver sees it."""

    def __init__(self, told: list[tuple[str, str]]) -> None:
        self.told = told

    async def forget(self, to: str) -> int:
        self.told.append(("event", to))
        return 0


@pytest.mark.asyncio
@pytest.mark.parametrize("gone, trashed", [(True, False), (False, False), (True, True)])
async def test_the_receiver_decides_then_scheduling_then_event_forget(
    key: None,
    home: Path,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
    gone: bool,
    trashed: bool,
) -> None:
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: gone)
    monkeypatch.setattr(chat_gone, "is_trashed", lambda _chat: trashed)
    told: list[tuple[str, str]] = []
    wakes = await _wakes()
    real = wakes.forget

    async def forget(to: str) -> list[str]:
        told.append(("scheduling", to))
        return await real(to)

    monkeypatch.setattr(wakes, "forget", forget)
    state = wakes._orch.dashboard_state
    state._mcp_events = Events(told)
    try:
        made = await wakes.schedule(CHAT, "repeat", {"every_secs": 3600}, follows=True)
        goes = gone and not trashed
        assert await wakes.reader._forget(CHAT, state, chat_gone.GONE_SECS) is goes
        assert told == ([("scheduling", CHAT.inbox), ("event", CHAT.inbox)] if goes else [])
        assert (wakes.cron.get_job(made["id"]) is None) is goes
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_restart_after_the_services_forgot_removes_the_inbox_at_the_next_start(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    monkeypatch.setattr(chat_gone, "is_trashed", lambda _chat: False)
    wakes = await _wakes()
    try:
        await wakes.schedule(CHAT, "repeat", {"every_secs": 3600}, follows=True)
        wakes._open().ensure(key=CHAT.inbox)
        # Scheduling and Event forgot it; the gateway stops before its inbox goes.
        assert await wakes.reader._forget(CHAT, wakes._orch.dashboard_state, 0) is True
        assert not wakes._jobs_of(CHAT)
        assert CHAT.inbox in _keys(wakes)
    finally:
        await wakes.stop()
    again = build(_orch(), ENTRY)
    await again.start()
    try:
        assert CHAT.inbox not in _keys(again)
    finally:
        await again.stop()


@pytest.mark.asyncio
async def test_a_send_after_the_inbox_went_makes_it_again_only_once_the_chat_is_back(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = [True]
    monkeypatch.setattr(chat_gone, "is_gone", lambda _s, c, _l: gone[0] and c == CHAT)
    wakes = await _wakes()
    try:
        wakes._open().ensure(key=CHAT.inbox)
        wakes._open().ensure(key=OTHER.inbox)
        assert await wakes.reader.reclaim() == 1
        # A send on its way when the inbox went: refused, and no inbox is made.
        with pytest.raises(Fault) as refused:
            await wakes.send(CHAT, EVENT)
        assert refused.value.code == "forbidden"
        assert CHAT.inbox not in _keys(wakes)
        await wakes.send(OTHER, {**EVENT, "id": "evt_other"})  # another chat sends as ever
        # Restored from Trash: it sends, and so it can schedule, again.
        gone[0] = False
        await wakes.send(CHAT, {**EVENT, "id": "evt_back"})
        assert CHAT.inbox in _keys(wakes)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_gone_chat_with_no_loops_loses_its_inbox_and_no_service_is_told(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    wakes = await _wakes()
    told: list[str] = []

    async def forget(_chat: Any, _state: Any, _late: float) -> bool:
        told.append("forget")
        return True

    monkeypatch.setattr(wakes.reader, "_forget", forget)
    try:
        wakes._open().ensure(key=CHAT.inbox)
        assert await wakes.reader.reclaim() == 1
        assert CHAT.inbox not in _keys(wakes)
        assert told == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_mark_stays_while_nothing_can_tell_whether_the_chat_is_back(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    wakes = await _wakes()
    try:
        wakes._open().ensure(key=CHAT.inbox)
        assert await wakes.reader.reclaim() == 1
        state, wakes._orch.dashboard_state = wakes._orch.dashboard_state, None
        assert await wakes.reader.may_send(CHAT) is True  # the send goes, as before
        wakes._orch.dashboard_state = state
        # A transcript that cannot be read: no answer either way.
        monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: False)
        assert await wakes.reader.may_send(CHAT) is True
        monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
        assert await wakes.reader.may_send(CHAT) is False  # and the mark stayed
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_chat_that_schedules_again_drops_its_mark(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    wakes = await _wakes()
    try:
        wakes._open().ensure(key=CHAT.inbox)
        assert await wakes.reader.reclaim() == 1
        # Restored from Trash, it schedules: its own transcript reads again.
        monkeypatch.setattr(chat_gone, "saved_meta", lambda _s, _c: {"created_at": CHAT.born})
        await wakes.schedule(CHAT, "once", {"at_ts": time.time() + 600}, follows=True)
        assert CHAT.inbox not in wakes.reader._forgotten
        # Deleted again before the wake: it goes to the inbox, as on main, and the
        # Receiver drops it there.
        monkeypatch.setattr(chat_gone, "saved_meta", lambda _s, _c: {})
        await wakes.send(CHAT, EVENT)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_chat_still_gone_sets_no_schedule(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    wakes = await _wakes()
    try:
        wakes._open().ensure(key=CHAT.inbox)
        assert await wakes.reader.reclaim() == 1
        with pytest.raises(ValueError, match="deleted"):
            await wakes.schedule(CHAT, "once", {"at_ts": time.time() + 600}, follows=True)
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


def test_the_event_rows_are_read_under_any_folder_name(tmp_path: Path) -> None:
    from kiro_crew.events.local import LocalEvents, addresses_in

    # A "#" cuts an unquoted file URI short; Windows takes it in a folder name.
    path = tmp_path / "crew#work" / "events" / "events.db"
    events = LocalEvents(path, SimpleNamespace(send=None))  # type: ignore[arg-type]
    events.put(
        subscription={
            "id": "evs_1",
            "made_by": "s1",
            "to": CHAT.inbox,
            "source": {"kind": "mcp", "server": "x"},
        }
    )
    assert addresses_in(path) == {CHAT.inbox}
    assert addresses_in(tmp_path / "none" / "events.db") == set()
    assert not (tmp_path / "crew").exists()  # nothing was made under a cut name


@pytest.mark.asyncio
async def test_the_marks_are_bounded_oldest_out(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import wake_receiver

    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    monkeypatch.setattr(wake_receiver, "CHATS_MAX", 2)
    chats = [
        Conversation(f"tab-{n}", f"dashboard_tab-{n}", "2026-12-26T00:00:00") for n in (1, 2, 3)
    ]
    wakes = await _wakes()
    try:
        for one in chats:
            wakes._open().ensure(key=one.inbox)
            assert await wakes.reader.reclaim() == 1
        assert list(wakes.reader._forgotten) == [chats[1].inbox, chats[2].inbox]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_event_row_keeps_the_inbox_while_no_source_runs(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.resource_event_sink import store_path
    from kiro_crew.events.local import LocalEvents

    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    events = LocalEvents(store_path(home), SimpleNamespace(send=None))  # type: ignore[arg-type]
    row = {
        "id": "evs_1",
        "made_by": "s1",
        "to": CHAT.inbox,
        "source": {"kind": "mcp", "server": "x"},
    }
    events.put(subscription=row)
    wakes = await _wakes()
    try:
        wakes._open().ensure(key=CHAT.inbox)
        wakes._open().ensure(key=OTHER.inbox)
        assert await wakes.reader.reclaim() == 1
        assert CHAT.inbox in _keys(wakes) and OTHER.inbox not in _keys(wakes)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_first_schedule_that_starts_the_engine_reclaims_without_waiting_on_itself(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.testing.wait import default_timeout

    monkeypatch.setattr(chat_gone, "is_gone", lambda _s, c, _l: c == OTHER)
    wakes = build(_orch(), ENTRY)
    try:
        await wakes.start(lazy=True)
        assert wakes.cron is None  # nothing stored yet: the first schedule starts it
        wakes._open().ensure(key=OTHER.inbox)
        made = await asyncio.wait_for(
            wakes.schedule(CHAT, "once", {"at_ts": time.time() + 600}, follows=True),
            default_timeout(),
        )
        assert made["id"] and OTHER.inbox not in _keys(wakes)
    finally:
        await wakes.stop()


class Source:
    def __init__(self) -> None:
        self.cancelled: list[tuple[str, str, str]] = []

    async def cancel(self, session_key: str, to: str, row_id: str) -> bool:
        self.cancelled.append((session_key, to, row_id))
        # The source ends polled rows only: a resource row is not its own.
        return row_id != "res"


@pytest.mark.asyncio
async def test_the_event_side_ends_only_that_addresss_rows_through_its_source() -> None:
    rows = [
        {"id": "a", "made_by": "s1", "to": CHAT.inbox},
        {"id": "b", "made_by": "s2", "to": CHAT.inbox},
        {"id": "c", "made_by": "s1", "to": OTHER.inbox},
        {"id": "res", "made_by": "s1", "to": CHAT.inbox},
    ]
    source = Source()
    events = McpEvents(
        source,  # type: ignore[arg-type]
        holders=None,
        servers=frozenset,
        events=SimpleNamespace(all_rows=lambda: rows),  # type: ignore[arg-type]
    )
    assert await events.forget(CHAT.inbox) == 2
    assert source.cancelled == [
        ("s1", CHAT.inbox, "a"),
        ("s2", CHAT.inbox, "b"),
        ("s1", CHAT.inbox, "res"),
    ]
    assert await McpEvents(source, None, frozenset).forget(CHAT.inbox) == 0  # type: ignore[arg-type]
