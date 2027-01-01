"""A long list's rename, move and close are told from the edited rows alone.

Every line is read from a real instance log. ``_whole_list_adds_nothing`` compares the
whole list afterwards, as a slots broadcast does: it writes nothing when the edited rows
were told as the whole list has them.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from test_crew_api_chat_list_events import (  # noqa: F401 -- log is a fixture
    _brief,
    _chat,
    _lines,
    log,
)

from kiro_crew import fabric_slots_push
from kiro_crew.dashboard import chat_list_edits_fabric as edits
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

LEAD, WORKER, OTHER = "chat-0", "chat-1", "chat-2"
CHATS = (LEAD, WORKER, OTHER, "chat-3")


class _Kit:
    """A real dashboard state whose list every reader has been told."""

    def __init__(self, state: DashboardState, written: Any) -> None:
        self.state, self.log, self.read, self.built = state, written, 0, []
        self.parents: dict[str, Any] = {}

    async def told(self) -> list[tuple[str, dict[str, Any]]]:
        """The lines written since the last read, once every queued one is, and every one
        these ask for."""
        newest = None
        while (queued := turn_events._NEWEST.get(self.state)) is not newest:
            newest = queued
            await finished(newest, "the queued lines are written")
        lines = _brief(_lines(self.log))
        new, self.read = lines[self.read :], len(lines)
        return new

    async def whole_list_adds_nothing(self) -> bool:
        list_events.observe(self.state, self.state.serialize_slots())
        return await self.told() == []

    def rename(self, key: str, title: str) -> None:
        self.state._slots[key].title = title
        self.state.push_slot_patch(key, ["title"])

    def move(self, key: str, parent: str | None) -> None:
        self.parents[key] = parent and {"slot": parent, "key": parent}
        self.state.push_lineage_patch()

    def close(self, key: str) -> None:
        self.state._slots.pop(key)
        self.state.push_slot_removed(key)

    def open(self, key: str) -> None:
        with self.state.suspend_slots_push():
            self.state.get_or_create_slot(key, origin=SlotOrigin.USER)
            self.state._slots_push_pending = False  # its broadcast is not what is tested

    def start(self, key: str, turn: int) -> None:
        list_events.publish_turn_started(self.state, self.state._slots[key], turn)


@pytest_asyncio.fixture
async def kit(monkeypatch, tmp_path, log) -> _Kit:  # noqa: F811 -- the fixture
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(fabric_slots_push, "_SLICED_PASS_MIN_ROWS", 1)
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    made = _Kit(state, log)

    def attach(rows, _aliases=None) -> None:
        for row in rows:
            row["parent"] = made.parents.get(row["key"])

    monkeypatch.setattr("kiro_crew.dashboard.state._attach_slot_parents", attach)
    for key in CHATS:
        made.open(key)
    state.push_lineage_patch()
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    assert [kind for kind, _data in await made.told()] == ["chat.created"] * len(CHATS)
    real = state.serialize_slot

    def serialize_slot(slot, **kwargs):
        made.built.append(slot.key)
        return real(slot, **kwargs)

    monkeypatch.setattr(state, "serialize_slot", serialize_slot)
    return made


@pytest.mark.asyncio
async def test_a_rename_is_told_from_its_own_row(kit) -> None:
    kit.move(WORKER, LEAD)
    await kit.told()
    kit.built.clear()
    kit.rename(WORKER, "Fix the login page")
    assert await kit.told() == [
        ("chat.updated", {"chat": _chat(WORKER), "changed": ["title"], "status": "idle"})
    ]
    assert set(kit.built) == {WORKER}
    assert await kit.whole_list_adds_nothing(), "the rename lost the chat's parent"


@pytest.mark.asyncio
async def test_a_move_is_told_from_the_chat_and_its_parent(kit) -> None:
    kit.built.clear()
    kit.move(WORKER, LEAD)
    assert set(kit.built) == {WORKER, LEAD}
    assert await kit.told() == [
        ("chat.updated", {"chat": _chat(WORKER), "changed": ["parent_id"], "status": "idle"})
    ]
    assert await kit.whole_list_adds_nothing()
    kit.move(WORKER, None)
    assert [data["changed"] for _kind, data in await kit.told()] == [["parent_id"]]
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_a_turn_reads_after_the_edits_made_before_it_and_waits_for_nothing(kit) -> None:
    """A worker is named, bound and started at once, in a list no broadcast is due for."""
    kit.state._slots_last_pass_secs = 1000.0
    kit.rename(WORKER, "Fix the login page")
    kit.move(WORKER, LEAD)
    kit.start(WORKER, 1)
    kit.start(OTHER, 1)
    told = await kit.told()
    assert [(kind, data["chat"]) for kind, data in told] == [
        ("chat.updated", _chat(WORKER)),
        ("chat.turn.started", _chat(WORKER)),
        ("chat.turn.started", _chat(OTHER)),
    ]
    assert told[0][1]["changed"] == ["title", "parent_id"]


@pytest.mark.asyncio
async def test_a_new_worker_bound_before_any_list_has_it_is_created_with_its_parent(kit) -> None:
    kit.open("worker-new")
    kit.move("worker-new", LEAD)
    kit.start("worker-new", 1)
    assert await kit.told() == [
        ("chat.created", {"chat": _chat("worker-new"), "status": "idle"}),
        ("chat.turn.started", {"chat": _chat("worker-new"), "turn": 1}),
    ]
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_closes_at_once_share_a_line_that_builds_no_row(kit) -> None:
    kit.built.clear()
    kit.close(WORKER)
    kit.close(OTHER)
    assert kit.built == [] and edits._LINES[kit.state].queued == 1
    assert sorted(await kit.told(), key=str) == sorted(
        [("chat.closed", {"chat": _chat(key)}) for key in (WORKER, OTHER)], key=str
    )
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_a_chat_renamed_and_then_closed_is_told_both(kit) -> None:
    kit.rename(WORKER, "Fix the login page")
    kit.close(WORKER)
    assert [kind for kind, _data in await kit.told()] == ["chat.updated", "chat.closed"]
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_a_chat_opened_after_a_close_in_the_same_line_stays_open(kit) -> None:
    kit.close(WORKER)
    kit.open("chat-new")
    kit.rename("chat-new", "Started just now")
    assert edits._LINES[kit.state].queued == 1
    assert sorted((kind, data["chat"]) for kind, data in await kit.told()) == [
        ("chat.closed", _chat(WORKER)),
        ("chat.created", _chat("chat-new")),
    ]
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_an_edit_after_a_turn_was_queued_takes_a_line_after_it(kit) -> None:
    kit.rename(WORKER, "First")
    kit.start(WORKER, 1)
    kit.close(WORKER)
    assert [kind for kind, _data in await kit.told()] == [
        "chat.updated",
        "chat.turn.started",
        "chat.closed",
    ]


@pytest.mark.asyncio
async def test_a_chat_the_list_leaves_out_is_never_named(kit) -> None:
    kit.open("private")
    kit.state._slots["private"].memory_mode = "incognito"
    kit.rename("private", "A secret plan")
    kit.move("private", LEAD)
    kit.move(OTHER, "private")
    kit.close("private")
    assert _chat("private") not in str(await kit.told())
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_no_chat_is_reported_closed_while_a_start_still_restores_chats(
    kit, monkeypatch
) -> None:
    monkeypatch.setattr(type(kit.state), "slot_list_rebuilding", True)
    kit.close(WORKER)
    assert await kit.told() == []


@pytest.mark.asyncio
async def test_before_the_first_list_an_edit_leaves_the_chats_to_that_list(kit) -> None:
    list_events._book(kit.state).rows = None
    kit.rename(WORKER, "Fix the login page")
    kit.close(OTHER)
    assert await kit.told() == []


@pytest.mark.asyncio
async def test_a_shutdown_waits_for_an_edit_s_line(kit) -> None:
    kit.rename(WORKER, "Fix the login page")
    assert await turn_events.drain_chat_turn_writes()
    assert len(_brief(_lines(kit.log))) == kit.read + 1


@pytest.mark.asyncio
async def test_lines_the_writer_does_not_take_are_bounded_and_the_readers_resync(
    kit, monkeypatch
) -> None:
    lost: list[bool] = []
    monkeypatch.setattr(turn_events, "_lose_unwritten", lambda: lost.append(True))
    writes = asyncio.Event()
    list_events._chain(kit.state, writes.wait, on_loop=True)
    for n in range(list_events.QUEUE_MAX + 3):
        kit.rename(WORKER, f"Title {n}")
        list_events._chain(kit.state, lambda: None)  # what keeps the next edit off this line
    assert edits._LINES[kit.state].queued == list_events.QUEUE_MAX
    writes.set()
    await kit.told()
    assert lost
    kit.rename(WORKER, "After it")
    assert [kind for kind, _data in await kit.told()] == ["chat.updated"]


@pytest.mark.asyncio
async def test_an_edit_that_cannot_be_read_never_fails_its_caller(kit, monkeypatch, caplog) -> None:
    def failing(*_args, **_kwargs):
        raise RuntimeError("no list")

    monkeypatch.setattr(edits, "slot_history_key", failing)
    kit.close(WORKER)
    assert "Crew API chat list close not queued: RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_a_short_list_is_compared_whole_on_the_next_loop_step(kit, monkeypatch) -> None:
    monkeypatch.setattr(fabric_slots_push, "_SLICED_PASS_MIN_ROWS", len(CHATS) + 1)
    kit.built.clear()
    kit.rename(WORKER, "Fix the login page")
    assert kit.state not in edits._EDITS
    await asyncio.sleep(0)
    assert set(kit.built) == set(CHATS)
    assert [data["changed"] for _kind, data in await kit.told()] == [["title"]]


def _a_conductor_closes(kit: _Kit) -> None:
    kit.parents[WORKER] = None
    kit.close(LEAD)


def _a_chat_closes_while_a_result_tab_shows_it(kit: _Kit) -> None:
    kit.close(WORKER)


def _a_chat_is_named_after_a_change_no_one_was_told(kit: _Kit) -> None:
    kit.state._slots[OTHER].title = "Changed with no push"
    kit.rename(WORKER, "Fix the login page")


@pytest.mark.parametrize(
    ("edit", "tells"),
    [
        (_a_conductor_closes, {("chat.closed", LEAD), ("chat.updated", WORKER)}),
        (_a_chat_closes_while_a_result_tab_shows_it, {("chat.closed", WORKER)}),
        (
            _a_chat_is_named_after_a_change_no_one_was_told,
            {("chat.updated", WORKER), ("chat.updated", OTHER)},
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_short_list_is_compared_whole_after_an_edit_told_behind_a_waiting_one(
    kit, monkeypatch, edit: Any, tells: set[tuple[str, str]]
) -> None:
    """No slots broadcast follows these edits, and each changes what its own row does not show."""
    kit.move(WORKER, LEAD)
    kit.open("workflow-1")
    kit.state._slots["workflow-1"].linked_session_key = slot_history_key(kit.state._slots[WORKER])
    await kit.told()
    assert await kit.whole_list_adds_nothing()
    monkeypatch.setattr(fabric_slots_push, "_SLICED_PASS_MIN_ROWS", len(CHATS) + 2)
    writes = asyncio.Event()
    list_events._chain(kit.state, writes.wait, on_loop=True)
    list_events.observe(kit.state, kit.state.serialize_slots())  # a broadcast's list waits
    edit(kit)
    assert kit.state in edits._EDITS
    writes.set()
    told = await kit.told()
    assert {(kind, data["chat"]) for kind, data in told} == {(k, _chat(key)) for k, key in tells}
    assert await kit.whole_list_adds_nothing()


@pytest.mark.asyncio
async def test_the_edits_of_a_short_list_ask_for_one_whole_list_at_a_time(kit, monkeypatch) -> None:
    monkeypatch.setattr(fabric_slots_push, "_SLICED_PASS_MIN_ROWS", len(CHATS) + 1)
    waiting, most = list_events._WAITING[kit.state], 0
    writes = asyncio.Event()
    list_events._chain(kit.state, writes.wait, on_loop=True)
    list_events.observe(kit.state, kit.state.serialize_slots())
    for n in range(20):
        kit.rename(WORKER, f"Title {n}")
        list_events._chain(kit.state, lambda: None)  # what keeps the next edit off this line
    real = list_events.observe

    def observe(state: Any, rows: Any) -> None:
        nonlocal most
        real(state, rows)
        most = max(most, len(waiting.items))

    monkeypatch.setattr(list_events, "observe", observe)
    writes.set()
    assert len(await kit.told()) == 20
    assert most == 1
