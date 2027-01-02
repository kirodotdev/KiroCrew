"""The chat list's events on the instance stream (``crew_api_chat_list_events``).

What is pinned: each event names only a chat ``GET /v1/crew/chats`` lists to the
reader, for every way the gateway writes one; a chat entering or leaving the list is
created or closed, never updated; ``chat.updated`` names only the fields that changed
and stays quiet for a running chat's activity time; a reader that drops and resyncs
from the list ends with the same picture as one that never dropped; and the book the
shutdown step keeps lets the next gateway report a chat that closed while it was down.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_app_credential as kit
from test_crew_api_chats import _grant, _row
from test_crew_api_chats import _slot as _plain_slot
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog
from kiro_crew.shared_crew.contracts import (
    AttributionAvailability,
    Principal,
    PrincipalKind,
    SessionAttribution,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, wait_until

audit, clock, store = kit.audit, kit.clock, kit.store

SECRET = b"s" * 32


class _Ref(SimpleNamespace):
    """A slot or state the publisher can hold a weak reference to, as it holds a real one."""

    __hash__ = object.__hash__


def _slot(**fields: Any) -> _Ref:
    return _Ref(**vars(_plain_slot(**fields)))


OWNER_ID = "U_HOST_OWNER"
ME = Principal(id="p_" + "a" * 32, kind=PrincipalKind.HUMAN)
TEAMMATE = Principal(id="p_" + "b" * 32, kind=PrincipalKind.HUMAN)


@pytest.fixture
def log(tmp_path, monkeypatch) -> InstanceLog:
    # Its lines are read right after a revoke: wait for them however slow the disk is.
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization_streams.WAIT_SECS", FALLBACK_TIMEOUT_SECS
    )
    log = InstanceLog(directory=tmp_path / "instance")
    monkeypatch.setattr(instance_events, "gateway_instance_log", lambda: log)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: SECRET)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_models.usable_models", lambda: [{"id": "kirocrew"}]
    )
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_instance._instance_id", lambda: "crew-1")
    monkeypatch.setattr(
        "kiro_crew.shared_crew.owner.owner_principal_ids", lambda _owner="": frozenset({ME.id})
    )
    monkeypatch.setattr(list_events, "_book_path", lambda: tmp_path / list_events.BOOK_FILE)
    # The wait before a list is compared has its own tests (test_crew_api_chat_list_settle.py).
    monkeypatch.setattr(list_events, "SETTLE_SECS", 0)
    return log


def _lines(log: InstanceLog, key: str = OWNER_STREAM) -> list[dict[str, Any]]:
    return list(log.events_after(key, 0, 1000)["events"])


def _chat(key: str) -> str:
    return rows_mod.chat_id(rows_mod.id_key(SECRET), f"dashboard:{key}")


def _brief(lines: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    return [(line["type"], line["data"]) for line in lines]


class _World:
    """The sidebar rows and live slots one list is taken from."""

    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows = [dict(row) for row in rows]
        self.slots = {row["key"]: _slot(key=row["key"]) for row in self.rows}

    def put(self, row: dict[str, Any], slot: Any = None) -> None:
        self.rows = [r for r in self.rows if r["key"] != row["key"]] + [dict(row)]
        slot = slot if slot is not None else self.slots.get(row["key"]) or _slot()
        slot.key = row["key"]
        self.slots[row["key"]] = slot

    def drop(self, key: str) -> None:
        self.rows = [r for r in self.rows if r["key"] != key]
        self.slots.pop(key, None)

    def compare(self, book: Any) -> None:
        list_events._compare(book, OWNER_ID, [dict(r) for r in self.rows], dict(self.slots))


def _started(*rows: dict[str, Any]) -> tuple[_World, Any]:
    world = _World(*rows)
    book = list_events._Book()
    book.rows = list_events._build(book, OWNER_ID, world.rows, world.slots)
    return world, book


# -- what one comparison writes --------------------------------------------------------


def test_the_first_list_with_no_book_reports_every_listed_chat_after_an_earlier_cursor(log) -> None:
    cursor = log.events_after(OWNER_STREAM, 0, 0)["latest_seq"]
    world = _World(
        _row("c1", 1),
        _row("c2", 2),
        _row("hidden", 3, memory_mode="incognito"),
        # A chat an app made with chats:write (crew_api_app_chats) is not reported either.
        _row("grant-chat", 4, app="local-grant:grt_AAAAAAAAAAAAAAAA"),
    )
    book = list_events._Book()
    world.compare(book)
    assert book.rows is not None and set(book.rows) == {_chat("c1"), _chat("c2")}
    page = log.events_after(OWNER_STREAM, cursor, 1000)
    assert _brief(page["events"]) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
    ]
    picture: dict[str, str] = {}
    _apply(picture, page["events"])
    assert picture == _picture_of_list(world)
    world.compare(book)
    assert log.events_after(OWNER_STREAM, page["latest_seq"], 1000)["events"] == []


def test_open_change_and_close_reach_the_owner_and_a_grant_as_ids_only(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    world, book = _started(_row("c1", 1))
    world.put(_row("c2", 2))
    world.compare(book)
    world.put(_row("c2", 2, pending_approval=True))
    world.compare(book)
    world.drop("c2")
    world.compare(book)
    expected = [
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
        ("chat.updated", {"chat": _chat("c2"), "changed": ["status"], "status": "needs_approval"}),
        ("chat.closed", {"chat": _chat("c2")}),
    ]
    mine, theirs = _lines(log), _lines(log, grant)
    assert _brief(mine) == _brief(theirs) == expected
    assert [line["seq"] for line in theirs] == [1, 2, 3]
    for line in mine + theirs:
        assert (line["conversation"], line["response"]) == (None, None)
        assert "Plan" not in json.dumps(line)


def test_a_comparison_that_finds_nothing_new_writes_nothing(log) -> None:
    world, book = _started(_row("c1", 1), _row("c2", 2))
    world.compare(book)
    world.compare(book)
    assert _lines(log) == []


def test_only_the_fields_that_changed_are_named_in_the_rows_order(log) -> None:
    world, book = _started(_row("c1", 1))
    world.put(_row("c1", 1, title="Renamed", last_conv_role="assistant"))
    world.compare(book)
    [(kind, data)] = _brief(_lines(log))
    assert kind == "chat.updated"
    assert data["changed"] == ["title", "last_speaker"]
    assert "Renamed" not in json.dumps(_lines(log))


def test_a_running_chats_activity_time_alone_sends_nothing_until_its_next_change(log) -> None:
    world, book = _started(
        _row("c1", 1, running=True, last_activity_ts="2026-12-01T10:01:00+00:00")
    )
    for second in range(1, 30):
        world.put(
            _row("c1", 1, running=True, last_activity_ts=f"2026-12-01T10:01:{second:02d}+00:00")
        )
        world.compare(book)
    assert _lines(log) == []
    world.put(_row("c1", 1, running=False, last_activity_ts="2026-12-01T10:01:40+00:00"))
    world.compare(book)
    [(kind, data)] = _brief(_lines(log))
    assert (kind, data["changed"], data["status"]) == (
        "chat.updated",
        ["last_activity_at", "status"],
        "idle",
    )


def test_an_idle_chats_activity_time_is_a_change(log) -> None:
    world, book = _started(_row("c1", 1, last_activity_ts="2026-12-01T10:01:00+00:00"))
    world.put(_row("c1", 1, last_activity_ts="2026-12-01T10:02:00+00:00"))
    world.compare(book)
    assert [data["changed"] for _kind, data in _brief(_lines(log))] == [["last_activity_at"]]


# -- moving into and out of the list ---------------------------------------------------


@pytest.mark.parametrize(
    ("left", "slot"),
    [
        ({"memory_mode": "temporary"}, None),
        ({"memory_mode": "incognito"}, None),
        ({}, _slot(_pending_memory_mode="temporary")),
        ({"app": "another-app"}, None),
        ({"app": "local-grant:grt_AAAAAAAAAAAAAAAA"}, None),
        ({}, _slot(channel_origin=True)),
    ],
    ids=["temporary", "incognito", "switching", "app-owned", "grant-chat", "channel"],
)
def test_a_chat_leaving_and_rejoining_the_list_is_closed_and_created(log, left, slot) -> None:
    world, book = _started(_row("c1", 1))
    world.put(_row("c1", 1, **left), slot)
    world.compare(book)
    world.put(_row("c1", 1), _slot())
    world.compare(book)
    assert [kind for kind, _data in _brief(_lines(log))] == ["chat.closed", "chat.created"]


def test_a_reset_closes_the_old_id_and_opens_the_new_one(log) -> None:
    world, book = _started(_row("c1", 1))
    world.put(_row("c1", 1, history_key="dashboard:c1-after-reset"))
    world.compare(book)
    new = rows_mod.chat_id(rows_mod.id_key(SECRET), "dashboard:c1-after-reset")
    assert [(kind, data["chat"]) for kind, data in _brief(_lines(log))] == [
        ("chat.closed", _chat("c1")),
        ("chat.created", new),
    ]


# -- what a grant may learn ------------------------------------------------------------


def _recorded(creator: Principal) -> SessionAttribution:
    return SessionAttribution(creator=creator, availability=AttributionAvailability.RECORDED)


#: Every kind of chat the list leaves out, as (row fields, slot, Shared Crew on).
_UNLISTED = [
    pytest.param({"memory_mode": "incognito"}, _slot(), False, id="incognito"),
    pytest.param({"memory_mode": "temporary"}, _slot(), False, id="temporary"),
    pytest.param({}, _slot(_pending_memory_mode="incognito"), False, id="switching"),
    pytest.param({"app": "another-app"}, _slot(), False, id="app-owned"),
    pytest.param({}, _slot(channel_origin=True), False, id="channel-born"),
    pytest.param({"slack_origin_channel": "C1"}, _slot(), False, id="slack-born"),
    pytest.param({}, _slot(_dashboard_card_exempt=True), False, id="crew-api-turn"),
    pytest.param(
        {"key": "workflow-run", "history_key": "dashboard:c1"},
        _slot(linked_session_key="dashboard:c1"),
        False,
        id="workflow-result-tab",
    ),
    pytest.param({}, _slot(_attribution=_recorded(TEAMMATE)), True, id="another-persons"),
    pytest.param({}, _slot(_attribution=SessionAttribution.legacy()), True, id="unattributed"),
]


class _State:
    """The part of the dashboard state the publisher reads."""

    def __init__(self, world: _World) -> None:
        self.world = world
        self.owner_id = OWNER_ID
        self._background_tasks: set[Any] = set()

    @property
    def _slots(self) -> dict[str, Any]:
        return self.world.slots

    def serialize_slots(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.world.rows]

    def serialize_slot(self, slot: Any) -> dict[str, Any]:
        [row] = [dict(r) for r in self.world.rows if self.world.slots.get(r["key"]) is slot]
        return row


async def _settle(state: _State) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    for _ in range(3):
        await asyncio.sleep(0)  # flake-ok: lets call_soon run; the tasks are awaited next
    task = turn_events._NEWEST.get(state)
    if task is not None:
        await await_until(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(("fields", "slot", "shared"), _UNLISTED)
async def test_no_entry_point_names_a_chat_the_list_leaves_out(
    log, store, clock, monkeypatch, fields, slot, shared
) -> None:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: shared)
    grant = _grant(store, clock)["grant_id"]
    mine = _slot(_attribution=_recorded(ME)) if shared else _slot()
    world = _World(_row("c1", 1))
    mine.key = "c1"
    world.slots["c1"] = mine
    state = _State(world)
    book = list_events._Book()
    book.rows = list_events._build(book, OWNER_ID, world.rows, world.slots)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    judged: list[str] = []
    real = rows_mod.listed

    def spy(row, slot_, is_owner, **rules):
        judged.append(row["key"])
        return real(row, slot_, is_owner, **rules)

    monkeypatch.setattr(rows_mod, "listed", spy)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    fields = dict(fields)
    hidden = _row(fields.pop("key", "x"), 2, **fields)
    world.put(hidden, slot)
    key = hidden["key"]
    hidden_slot = world.slots[key]
    # Every way in: a slots pass, a patch's later pass, a turn start, a turn end.
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    world.put({**hidden, "running": True}, hidden_slot)
    list_events.observe_soon(state)
    await _settle(state)
    list_events.publish_turn_started(state, hidden_slot, 4)
    list_events.ensure_opened(state, hidden_slot)
    await _settle(state)
    world.drop(key)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert judged.count(key) >= 4, judged
    assert _lines(log) == [] and _lines(log, grant) == []


def test_a_grant_without_titles_never_hears_of_a_title(log, store, clock) -> None:
    grant = _grant(store, clock, chat_titles=False)["grant_id"]
    world, book = _started(_row("c1", 1))
    world.put(_row("c1", 1, title="Renamed"))
    world.compare(book)
    world.put(_row("c1", 1, title="Again", pending_approval=True))
    world.compare(book)
    assert [data["changed"] for _k, data in _brief(_lines(log))] == [
        ["title"],
        ["title", "status"],
    ]
    [(kind, data)] = _brief(_lines(log, grant))
    assert (kind, data["changed"], data["status"]) == ("chat.updated", ["status"], "needs_approval")
    assert _lines(log, grant)[0]["seq"] == 1


def test_a_paused_grant_gets_nothing(log, store, clock) -> None:
    grant = _grant(store, clock)["grant_id"]
    store.update(grant, pause=True, bots=None, caller=OWNER_ID)
    world, book = _started(_row("c1", 1))
    world.put(_row("c2", 2))
    world.compare(book)
    assert [kind for kind, _d in _brief(_lines(log))] == ["chat.created"]
    assert _lines(log, grant) == []


def test_a_resumed_grant_is_told_to_resync_for_what_its_pause_left_out(log, store, clock) -> None:
    store._instance_events = log
    grant = _grant(store, clock)["grant_id"]
    world, book = _started(_row("c1", 1))
    world.put(_row("c2", 2))
    world.compare(book)
    cursor = log.events_after(grant, 0, 100)["latest_seq"]
    store.update(grant, pause=True, bots=None, caller=OWNER_ID)
    world.drop(_row("c1", 1)["key"])
    world.compare(book)
    store.resume(grant, caller=OWNER_ID)
    with pytest.raises(Resync):
        log.events_after(grant, cursor, 100)
    latest = log.events_after(grant, None, 100)["latest_seq"]
    world.put(_row("c3", 3))
    world.compare(book)
    assert [kind for kind, _d in _brief(log.events_after(grant, latest, 100)["events"])] == [
        "chat.created"
    ]


def test_an_unreadable_grant_record_still_tells_the_owner(log, store, clock, monkeypatch) -> None:
    _grant(store, clock)
    world, book = _started(_row("c1", 1))

    def broken():
        raise OSError("record")

    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization.gateway_local_authorization", broken
    )
    world.put(_row("c2", 2))
    world.compare(book)
    assert [kind for kind, _d in _brief(_lines(log))] == ["chat.created"]


@pytest.mark.parametrize("revoked", ["before_its_marker", "before_its_line"])
def test_a_line_written_after_a_revoke_leaves_no_file_of_the_grant(
    log, store, clock, monkeypatch, revoked
) -> None:
    store._instance_events = log
    grant = _grant(store, clock)["grant_id"]
    if revoked == "before_its_marker":
        read = store.chat_list_readers

        def read_then_revoke() -> list[str]:
            found = read()
            assert store.revoke_grant(grant, caller=OWNER_ID)
            return found

        monkeypatch.setattr(store, "chat_list_readers", read_then_revoke)
    readers = list_events._readers()
    if revoked == "before_its_line":
        assert store.revoke_grant(grant, caller=OWNER_ID)
    assert grant in readers.keys
    assert list(log._dir().glob(f"{grant}.*")) == []
    list_events._write(list_events.CHAT_CREATED, readers.keys, chat=_chat("c1"), status="idle")
    assert list(log._dir().glob(f"{grant}.*")) == []
    assert _brief(_lines(log))[-1] == ("chat.created", {"chat": _chat("c1"), "status": "idle"})


# -- the sources that write a chat event -----------------------------------------------

_SRC = Path(inspect.getfile(list_events)).parent


def _writers() -> set[tuple[str, str]]:
    """Every (module, function) that writes an instance line of a chat event type."""
    chat_names = {"CHAT_CREATED", "CHAT_UPDATED", "CHAT_CLOSED", "CHAT_TURN_STARTED"}
    chat_names |= {"CHAT_TURN_COMPLETED"}
    found: set[tuple[str, str]] = set()
    for path in sorted(_SRC.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef):
                continue
            for call in ast.walk(func):
                if not (isinstance(call, ast.Call) and call.args):
                    continue
                name = getattr(call.func, "attr", getattr(call.func, "id", ""))
                first = call.args[0]
                label = getattr(first, "attr", getattr(first, "id", None))
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    label = "CHAT_" if first.value.startswith("chat.") else None
                if name in ("announce", "_write") and label and str(label).startswith("CHAT_"):
                    found.add((path.stem, func.name))
    return found


def test_every_chat_event_is_written_by_a_function_these_tests_drive() -> None:
    # A new writer must be added here and to the entry-point test above, which drives
    # each of these with every chat the list leaves out.
    assert _writers() == {
        ("crew_api_chat_turn_events", "_announce"),
        ("crew_api_chat_list_events", "_compare"),
        ("crew_api_chat_list_events", "_write_updated"),
        ("crew_api_chat_list_events", "_turn"),
    }


def test_every_chat_id_a_writer_names_comes_from_the_chat_lists_builder() -> None:
    source = inspect.getsource(list_events._build)
    assert "crew_api_chat_rows.build(" in source
    for name in ("_compare", "_turn"):
        assert "_build(" in inspect.getsource(getattr(list_events, name))


# -- turns ------------------------------------------------------------------------------


def test_a_turn_start_opens_a_chat_the_book_does_not_hold_then_names_its_turn(log) -> None:
    _world, book = _started(_row("c1", 1))
    row = _row("c2", 2, running=True)
    list_events._turn(book, OWNER_ID, row, _slot(), 9)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c2"), "status": "running"}),
        ("chat.turn.started", {"chat": _chat("c2"), "turn": 9}),
    ]
    list_events._turn(book, OWNER_ID, row, _slot(), 10)
    assert _brief(_lines(log))[-1] == ("chat.turn.started", {"chat": _chat("c2"), "turn": 10})
    assert len(_lines(log)) == 3


def test_a_turn_before_the_first_list_with_no_book_opens_its_chat_first(log) -> None:
    book = list_events._Book()
    world = _World(_row("c1", 1), _row("c2", 2, running=True))
    list_events._turn(book, OWNER_ID, _row("c2", 2, running=True), _slot(), 4)
    world.compare(book)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c2"), "status": "running"}),
        ("chat.turn.started", {"chat": _chat("c2"), "turn": 4}),
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]


def test_a_chat_opened_by_a_turn_before_the_first_list_closes_when_that_list_lacks_it(
    log,
) -> None:
    book = list_events._Book()
    world = _World(_row("c1", 1))
    list_events._turn(book, OWNER_ID, _row("c2", 2, running=True), _slot(), 4)
    world.compare(book)
    assert _brief(_lines(log))[2:] == [
        ("chat.closed", {"chat": _chat("c2")}),
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]


@pytest.mark.asyncio
async def test_a_held_end_of_a_chat_a_list_closed_while_it_was_out_reopens_it_first(
    log, store, clock
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    grant = _grant(store, clock)["grant_id"]
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    slot, row = world.slots["c1"], world.rows[0]
    # A close takes the chat out; a list taken meanwhile closes it in the book.
    world.drop("c1")
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert turn_events.publish_chat_turn_end(state, slot, 7, "cancelled") is None
    # The close fails and puts the chat back: the held end is written.
    world.put(row, slot)
    turn_events.announce_restored(slot)
    await _settle(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    chat = _chat("c1")
    for key in (OWNER_STREAM, grant):
        assert _brief(_lines(log, key)) == [
            ("chat.closed", {"chat": chat}),
            ("chat.created", {"chat": chat, "status": "idle"}),
            ("chat.turn.completed", {"chat": chat, "turn": 7, "result": "cancelled"}),
        ]


@pytest.mark.asyncio
async def test_one_turn_number_is_started_once(log) -> None:
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    for _ in range(3):
        list_events.publish_turn_started(state, world.slots["c1"], 5)
    await _settle(state)
    assert _brief(_lines(log)) == [("chat.turn.started", {"chat": _chat("c1"), "turn": 5})]


@pytest.mark.asyncio
async def test_lists_queued_behind_a_slow_write_report_every_flip_in_order(log) -> None:
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    gate = asyncio.Event()
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    for flip in range(20):
        world.put(_row("c1", 1, pending_approval=flip % 2 == 0))
        list_events.observe(state, state.serialize_slots())
    world.put(_row("c1", 1, pending_approval=True))
    list_events.observe(state, state.serialize_slots())
    gate.set()
    await _settle(state)
    assert [data["status"] for _k, data in _brief(_lines(log))] == [
        "needs_approval" if flip % 2 == 0 else "idle" for flip in range(21)
    ]
    assert all(
        kind == "chat.updated" and data["changed"] == ["status"]
        for kind, data in _brief(_lines(log))
    )


@pytest.mark.asyncio
async def test_a_stuck_writer_caps_lists_and_reports_only_the_latest_diff(
    log, caplog, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    written = []
    write_all = list_events._write_all

    def record_write(lines, keys):
        if OWNER_STREAM in keys:
            written.extend(lines)
        write_all(lines, keys)

    # Every line goes through it, one alone or a list's opened chats together.
    monkeypatch.setattr(list_events, "_write_all", record_write)

    world, book = _started(_row("c1", 1, title="Original"), _row("gone", 2))
    before = {chat: dict(row) for chat, row in book.rows.items()}
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    try:
        with caplog.at_level("WARNING", logger=list_events.__name__):
            for change in range(200):
                world.put(_row("c1", 1, title=f"Title {change}", pending_approval=True))
                world.drop("gone")
                world.put(_row("new", 3))
                list_events.observe(state, state.serialize_slots())
                list_events._compare_waiting(state)
                # Before the bounded queue, each waiting list was its own chain task.
                waiting = getattr(list_events, "_WAITING", {}).get(state)
                depth = len(waiting.items) if waiting is not None else len(state._background_tasks)
                assert depth <= 64
            assert list_events.QUEUE_MAX == 64
            # The old drain, the loss marker and the newest drain stay bounded.
            assert len(state._background_tasks) == 3
            assert len(waiting.items) == 1
            assert book.rows == before
            assert _lines(log) == []
            assert [
                record.getMessage()
                for record in caplog.records
                if record.name == list_events.logger.name
            ] == ["Crew API chat list queue overflow: dropped 64 lists"]
    finally:
        gate.set()
        await _settle(state)
    newest = list_events._build(book, OWNER_ID, world.rows, world.slots)
    expected = [("chat.closed", {"chat": chat}) for chat in before if chat not in newest]
    for chat, row in newest.items():
        if chat not in before:
            expected.append(("chat.created", {"chat": chat, "status": row["status"]}))
        else:
            changed = [name for name in list_events.WATCHED if before[chat][name] != row[name]]
            if changed:
                expected.append(
                    ("chat.updated", {"chat": chat, "changed": changed, "status": row["status"]})
                )
    with pytest.raises(Resync) as lost:
        log.events_after(OWNER_STREAM, 0, 1000)
    assert written == expected
    # The final loss marker also covers the newest comparison's events.
    assert lost.value.oldest_seq == log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    assert book.rows == newest
    assert not waiting.items and not waiting.overflow
    # A recovered queue reports every intermediate change again.
    world.put(_row("c1", 1, title="Recovered"))
    list_events.observe(state, state.serialize_slots())
    world.put(_row("c1", 1, title="Again"))
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert len(log.events_after(OWNER_STREAM, cursor, 1000)["events"]) == 2


@pytest.mark.asyncio
async def test_overflow_resyncs_readers_that_listed_a_chat_dropped_before_comparison(
    log, store, clock, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    grant = _grant(store, clock)["grant_id"]
    keys = (OWNER_STREAM, grant)
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    lost_after: list[dict[str, int]] = []
    lose = turn_events._lose_unwritten

    def record_loss() -> None:
        if len(lost_after) % 2 == 0:
            # The first marker follows the prior turn, before the newest list.
            assert all(
                log.events_after(key, None, 0)["latest_seq"] == cursors[key] + 1 for key in keys
            )
        else:
            # The second marker follows the episode's final comparison.
            for key in keys:
                assert _brief(log.events_after(key, lost_after[-1][key], 1000)["events"]) == [
                    (
                        "chat.updated",
                        {"chat": _chat("c1"), "changed": ["status"], "status": "needs_approval"},
                    )
                ]
        lose()
        lost_after.append({key: log.events_after(key, None, 0)["latest_seq"] for key in keys})

    monkeypatch.setattr(turn_events, "_lose_unwritten", record_loss)
    for episode in range(2):
        cursors = {key: log.events_after(key, None, 0)["latest_seq"] for key in keys}
        gate = asyncio.Event()

        async def slow() -> None:
            await gate.wait()

        blocker = asyncio.get_running_loop().create_task(slow())
        turn_events._NEWEST[state] = blocker
        try:
            list_events.publish_turn_started(state, world.slots["c1"], episode + 1)
            world.put(_row("x", 2))
            list_events.observe(state, state.serialize_slots())
            picture = _picture_of_list(world)  # A list fetch saw x while its write waited.
            assert _chat("x") in picture and _chat("x") not in book.rows
            world.drop("x")
            for _ in range(200):
                world.put(_row("c1", 1, pending_approval=True))
                list_events.observe(state, state.serialize_slots())
            assert len(lost_after) == episode * 2  # Loss cannot overtake the stuck writer.
        finally:
            gate.set()
            await _settle(state)
        assert len(lost_after) == (episode + 1) * 2
        assert not list_events._WAITING[state].overflow
        for key in keys:
            with pytest.raises(Resync):  # The HTTP event reader maps this to 410.
                log.events_after(key, cursors[key], 1000)
            assert log.events_after(key, lost_after[-1][key], 1000)["events"] == []
        picture = _picture_of_list(world)  # Refetch newest rows after resync_required.
        assert _chat("x") not in picture
        latest = {key: log.events_after(key, None, 0)["latest_seq"] for key in keys}
        world.put(_row("c1", 1))
        list_events.observe(state, state.serialize_slots())
        await _settle(state)
        for key in keys:
            lines = log.events_after(key, latest[key], 1000)["events"]
            assert _brief(lines) == [
                ("chat.updated", {"chat": _chat("c1"), "changed": ["status"], "status": "idle"})
            ]
            continued = dict(picture)
            _apply(continued, lines)
            assert continued == _picture_of_list(world)


@pytest.mark.asyncio
async def test_overflow_resyncs_again_after_a_reader_refetched_during_the_episode(
    log, store, clock, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    grant = _grant(store, clock)["grant_id"]
    keys = (OWNER_STREAM, grant)
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    compare = list_events._compare
    lose = turn_events._lose_unwritten
    losses = []

    def record_loss() -> None:
        assert threading.get_ident() != loop_thread
        lose()
        losses.append({key: log.events_after(key, None, 0)["latest_seq"] for key in keys})

    monkeypatch.setattr(turn_events, "_lose_unwritten", record_loss)
    for episode in range(2):
        cursors = {key: log.events_after(key, None, 0)["latest_seq"] for key in keys}
        writer_gate = asyncio.Event()
        comparing = asyncio.Event()
        release_compare = threading.Event()

        async def slow() -> None:
            await writer_gate.wait()

        def held_compare(*args, **kwargs) -> None:
            loop.call_soon_threadsafe(comparing.set)
            wait_until(release_compare.is_set, describe=lambda: "release the overflow comparison")
            compare(*args, **kwargs)

        monkeypatch.setattr(list_events, "_compare", held_compare)
        blocker = loop.create_task(slow())
        turn_events._NEWEST[state] = blocker
        try:
            for _ in range(list_events.QUEUE_MAX + 1):
                list_events.observe(state, state.serialize_slots())
            writer_gate.set()
            await await_until(comparing)
            assert len(losses) == episode * 2 + 1
            for key in keys:
                with pytest.raises(Resync):
                    log.events_after(key, cursors[key], 1000)
                cursors[key] = log.events_after(key, None, 0)["latest_seq"]
            # This chat's opening and closing are both dropped after the first marker.
            world.put(_row("x", 2))
            list_events.observe(state, state.serialize_slots())
            picture = _picture_of_list(world)
            assert _chat("x") in picture and _chat("x") not in book.rows
            world.drop("x")
            for _ in range(200):
                list_events.observe(state, state.serialize_slots())
            assert len(losses) == episode * 2 + 1
            assert len(list_events._WAITING[state].items) == 1
        finally:
            writer_gate.set()
            release_compare.set()
            await _settle(state)
        assert not list_events._WAITING[state].overflow
        for key in keys:
            with pytest.raises(Resync):
                log.events_after(key, cursors[key], 1000)
            assert log.events_after(key, losses[-1][key], 1000)["events"] == []
        assert len(losses) == (episode + 1) * 2
        picture = _picture_of_list(world)
        assert _chat("x") not in picture
        assert set(picture) == set(book.rows)


@pytest.mark.asyncio
async def test_a_list_observed_while_the_overflow_end_marker_is_written_is_compared_after_it(
    log, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    loop = asyncio.get_running_loop()
    lose = turn_events._lose_unwritten
    losses: list[int] = []
    marking_end = asyncio.Event()
    release_end = threading.Event()

    def record_loss() -> None:
        if len(losses) == 1:  # The episode's end marker waits for the test.
            loop.call_soon_threadsafe(marking_end.set)
            wait_until(release_end.is_set, describe=lambda: "release the end marker")
        lose()
        losses.append(log.events_after(OWNER_STREAM, None, 0)["latest_seq"])

    monkeypatch.setattr(turn_events, "_lose_unwritten", record_loss)
    writer_gate = asyncio.Event()

    async def slow() -> None:
        await writer_gate.wait()

    turn_events._NEWEST[state] = loop.create_task(slow())
    try:
        for _ in range(list_events.QUEUE_MAX + 1):
            list_events.observe(state, state.serialize_slots())
        writer_gate.set()
        await await_until(marking_end)
        world.put(_row("c1", 1, title="During the end marker"))
        list_events.observe(state, state.serialize_slots())
        assert len(list_events._WAITING[state].items) == 1  # Not dropped.
    finally:
        writer_gate.set()
        release_end.set()
        await _settle(state)
    assert len(losses) == 2
    assert not list_events._WAITING[state].overflow
    assert not list_events._WAITING[state].items
    after_end = log.events_after(OWNER_STREAM, losses[-1], 1000)["events"]
    assert _brief(after_end) == [
        ("chat.updated", {"chat": _chat("c1"), "changed": ["title"], "status": "idle"})
    ]
    # The queue does not stall: a later list is compared and written too.
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    world.put(_row("c1", 1, title="After the episode"))
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert _brief(log.events_after(OWNER_STREAM, cursor, 1000)["events"]) == [
        ("chat.updated", {"chat": _chat("c1"), "changed": ["title"], "status": "idle"})
    ]
    assert len(losses) == 2


@pytest.mark.asyncio
async def test_a_list_drain_does_not_compare_past_an_intervening_turn(log) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    try:
        world.put(_row("c1", 1, pending_approval=True))
        list_events.observe(state, state.serialize_slots())
        list_events.publish_turn_started(state, world.slots["c1"], 4)
        world.put(_row("c1", 1))
        list_events.observe(state, state.serialize_slots())
    finally:
        gate.set()
        await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.updated", {"chat": _chat("c1"), "changed": ["status"], "status": "needs_approval"}),
        ("chat.turn.started", {"chat": _chat("c1"), "turn": 4}),
        ("chat.updated", {"chat": _chat("c1"), "changed": ["status"], "status": "idle"}),
    ]


@pytest.mark.asyncio
async def test_queued_title_changes_back_to_the_original_reach_both_readers(
    log, store, clock
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    grant = _grant(store, clock)["grant_id"]
    world, book = _started(_row("c1", 1, title="A"))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    try:
        list_events.observe(state, state.serialize_slots())
        world.put(_row("c1", 1, title="B"))
        list_events.observe(state, state.serialize_slots())
        # A reader fetched B while its event still waited behind the writer.
        [listed] = rows_mod.build(
            world.rows,
            world.slots,
            id_key_bytes=rows_mod.id_key(SECRET),
            instance="crew-1",
            titles=True,
            models=frozenset({"kirocrew"}),
            is_owner=lambda _slot: True,
            shared=False,
        )
        assert listed["title"] == "B"
        world.put(_row("c1", 1, title="A"))
        list_events.observe(state, state.serialize_slots())
    finally:
        gate.set()
        await _settle(state)
    for key in (OWNER_STREAM, grant):
        lines = _lines(log, key)
        assert _brief(lines) == [
            ("chat.updated", {"chat": _chat("c1"), "changed": ["title"], "status": "idle"}),
            ("chat.updated", {"chat": _chat("c1"), "changed": ["title"], "status": "idle"}),
        ]
        picture = {listed["id"]: listed["title"]}
        for line in lines:
            if "title" in line["data"]["changed"]:
                # An update invalidates the title; fetch the current list again.
                picture[line["data"]["chat"]] = world.rows[0]["title"]
        assert picture == {_chat("c1"): "A"}


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", ["none", "queued", "compared"])
async def test_a_chat_opened_and_closed_in_queued_lists_reports_both_events(log, partial) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    try:
        world.put(_row("x", 2))
        list_events.observe(state, state.serialize_slots())
        picture = _picture_of_list(world)  # A reader lists x while its write waits.
        world.drop("x")
        state.slot_list_rebuilding = partial != "none"
        list_events.observe(state, state.serialize_slots())
        # Repeated observations must not report the same close twice.
        list_events.observe(state, state.serialize_slots())
        if partial == "queued":
            state.slot_list_rebuilding = False
            list_events.observe(state, state.serialize_slots())
    finally:
        gate.set()
        await _settle(state)
    if partial == "compared":
        assert _brief(_lines(log)) == [
            ("chat.created", {"chat": _chat("x"), "status": "idle"})
        ]  # Partial comparisons cannot close it yet.
        state.slot_list_rebuilding = False
        list_events.observe(state, state.serialize_slots())
        await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("x"), "status": "idle"}),
        ("chat.closed", {"chat": _chat("x")}),
    ]
    _apply(picture, _lines(log))
    assert picture == _picture_of_list(world)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert len(_lines(log)) == 2


@pytest.mark.asyncio
async def test_a_chat_returning_in_a_later_queued_list_is_created_again(
    log,
) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    try:
        world.put(_row("x", 2))
        world.put(_row("y", 3))
        list_events.observe(state, state.serialize_slots())
        picture = _picture_of_list(world)
        world.drop("x")
        list_events.observe(state, state.serialize_slots())
        world.drop("y")
        world.put(_row("x", 2))
        list_events.observe(state, state.serialize_slots())
    finally:
        gate.set()
        await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("x"), "status": "idle"}),
        ("chat.created", {"chat": _chat("y"), "status": "idle"}),
        ("chat.closed", {"chat": _chat("x")}),
        ("chat.closed", {"chat": _chat("y")}),
        ("chat.created", {"chat": _chat("x"), "status": "idle"}),
    ]
    _apply(picture, _lines(log))
    assert picture == _picture_of_list(world)


@pytest.mark.asyncio
async def test_a_state_no_gateway_serves_publishes_nothing(log) -> None:
    world = _World(_row("c1", 1))
    state = _State(world)
    list_events.observe(state, state.serialize_slots())
    list_events.publish_turn_started(state, world.slots["c1"], 1)
    await _settle(state)
    assert _lines(log) == []


# -- a reader that drops ---------------------------------------------------------------


def _picture_of_list(world: _World) -> dict[str, str]:
    rows = [dict(r) for r in world.rows]
    built = list_events._build(list_events._Book(), OWNER_ID, rows, dict(world.slots))
    return {chat: row["status"] for chat, row in built.items()}


def _apply(picture: dict[str, str], lines: list[dict[str, Any]]) -> None:
    for line in lines:
        data = line["data"]
        if line["type"] in ("chat.created", "chat.updated"):
            picture[data["chat"]] = data["status"]
        elif line["type"] == "chat.closed":
            picture.pop(data["chat"], None)


def test_a_reader_that_resyncs_from_the_list_ends_with_the_same_picture(log) -> None:
    world, book = _started(_row("c1", 1), _row("c2", 2))
    steady = _picture_of_list(world)
    dropped = dict(steady)
    dropped_seq = 0
    steps = [
        lambda: world.put(_row("c3", 3)),
        lambda: world.put(_row("c1", 1, running=True)),
        lambda: world.drop("c2"),
        lambda: log.lost(OWNER_STREAM),  # the dropped reader's stream breaks here
        lambda: world.put(_row("c1", 1, pending_approval=True)),
        lambda: world.put(_row("c4", 4, running=True)),
        lambda: world.put(_row("c3", 3, memory_mode="temporary")),
        lambda: world.put(_row("c1", 1)),
    ]
    for step in steps:
        step()
        world.compare(book)
        try:
            page = log.events_after(OWNER_STREAM, dropped_seq, 1000)
        except Resync as resync:
            # Read the list, then continue from latest_seq.
            dropped = _picture_of_list(world)
            dropped_seq = resync.latest_seq
            page = log.events_after(OWNER_STREAM, dropped_seq, 1000)
        _apply(dropped, page["events"])
        dropped_seq = page["latest_seq"]
    # The steady reader got every line written, in order; a gap line is no event.
    lines = [line for line in json_lines(log) if "type" in line]
    _apply(steady, lines)
    assert dropped == steady == _picture_of_list(world)


def json_lines(log: InstanceLog) -> list[dict[str, Any]]:
    path = log.directory / f"{OWNER_STREAM}.jsonl"
    return [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines() if text]


# -- the book across a restart ---------------------------------------------------------


def test_the_next_gateway_reports_a_chat_that_closed_while_it_was_down(log, tmp_path) -> None:
    state = _Ref()
    world, book = _started(_row("c1", 1), _row("c2", 2))
    list_events._BOOKS[state] = book
    assert list_events.save_book(state)
    saved = (tmp_path / list_events.BOOK_FILE).read_text(encoding="utf-8")
    assert "Plan" not in saved
    world.drop("c2")
    world.put(_row("c1", 1, title="Renamed while down"))
    fresh = list_events._Book()
    world.compare(fresh)
    assert _brief(_lines(log)) == [
        ("chat.closed", {"chat": _chat("c2")}),
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]
    assert not (tmp_path / list_events.BOOK_FILE).exists()


@pytest.mark.parametrize("content", ["not json", "[]", '{"chat_x": {"title": 1}}'])
def test_a_book_that_cannot_be_believed_is_dropped_and_the_list_starts_a_new_one(
    log, tmp_path, content
) -> None:
    (tmp_path / list_events.BOOK_FILE).write_text(content, encoding="utf-8")
    world = _World(_row("c1", 1))
    book = list_events._Book()
    world.compare(book)
    assert set(book.rows or {}) == {_chat("c1")}
    assert not (tmp_path / list_events.BOOK_FILE).exists()
    # What changed while the gateway was down is unknown: every reader resyncs.
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, 0, 1000)


def test_a_book_that_cannot_be_kept_says_so(log, monkeypatch, tmp_path) -> None:
    state = _Ref()
    _world, book = _started(_row("c1", 1))
    list_events._BOOKS[state] = book
    monkeypatch.setattr(list_events, "_book_path", lambda: tmp_path / "missing" / "\0bad")
    assert list_events.save_book(state) is False
    assert list_events.save_book(_Ref()) is True


# -- the stored line ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "data", "ok"),
    [
        ("chat.created", {"chat": "chat_1", "status": "idle"}, True),
        ("chat.created", {"chat": "chat_1", "status": "idle", "title": "x"}, False),
        ("chat.updated", {"chat": "chat_1", "changed": ["status"], "status": "idle"}, True),
        ("chat.updated", {"chat": "chat_1", "changed": [], "status": "idle"}, False),
        ("chat.updated", {"chat": "chat_1", "changed": [1], "status": "idle"}, False),
        ("chat.closed", {"chat": "chat_1"}, True),
        ("chat.closed", {"chat": "dashboard:c1"}, False),
        ("chat.turn.started", {"chat": "chat_1", "turn": 3}, True),
        ("chat.turn.started", {"chat": "chat_1", "turn": "3"}, False),
    ],
)
def test_the_instance_stream_accepts_only_an_ids_only_chat_list_line(kind, data, ok) -> None:
    raw = {
        "seq": 1,
        "event_id": "evt_1",
        "type": kind,
        "conversation": None,
        "response": None,
        "created_at": 1,
        "data": data,
    }
    if ok:
        assert instance_events._checked(raw, 0) == raw
    else:
        with pytest.raises(ValueError):
            instance_events._checked(raw, 0)


# -- the seams in the gateway ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_real_turn_queues_its_start_once_with_its_crew_log_turn_number(
    monkeypatch,
) -> None:
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent

    seen: list[tuple[str, int]] = []
    monkeypatch.setattr(
        list_events, "publish_turn_started", lambda _s, slot, turn: seen.append((slot.key, turn))
    )
    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
    )
    started = [int(call.args[1]) for call in record.crew_log if call.name == "on_turn_started"]
    [frame] = [f.payload for f in record.frames("chat.turn.completed")]
    assert seen == [(frame["slot"], started[0])]


class _Socket:
    """A dashboard socket that keeps every frame it is sent."""

    def __init__(self) -> None:
        from unittest.mock import AsyncMock

        self.closed = False
        self.send_str = AsyncMock()

    def get(self, key, default=None):
        return {"_is_dashboard_user": True}.get(key, default)

    def texts(self) -> list[str]:
        return [call.args[0] for call in self.send_str.call_args_list]


@pytest.mark.asyncio
async def test_the_slots_frames_are_the_same_whether_the_events_are_published(
    log, monkeypatch, tmp_path
) -> None:
    from unittest.mock import MagicMock

    from kiro_crew.dashboard.state import DashboardState, SlotOrigin

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state.get_or_create_slot("chat-a", origin=SlotOrigin.USER)
    socket = _Socket()
    state.register_ws(socket)  # type: ignore[arg-type]
    seen: list[str] = []
    real = list_events.observe

    def spy(state_: Any, rows: list[dict[str, Any]]) -> None:
        before = json.dumps(rows, sort_keys=True, default=str)
        real(state_, rows)
        assert json.dumps(rows, sort_keys=True, default=str) == before  # never changed
        seen.append(before)

    monkeypatch.setattr(list_events, "observe", spy)
    state._do_slots_broadcast()
    await asyncio.sleep(0)  # flake-ok: lets the fire-and-forget socket send run
    quiet = socket.texts()
    socket.send_str.reset_mock()
    list_events.serve(state)
    state._do_slots_broadcast()
    await asyncio.sleep(0)  # flake-ok: as above
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    task = turn_events._NEWEST.get(state)
    if task is not None:
        await await_until(task)
    assert socket.texts() == quiet and quiet
    assert len(seen) == 2


# -- a restart's restore ------------------------------------------------------------------


def _saved(log, tmp_path, *rows: dict[str, Any]) -> list_events._Book:
    """A fresh gateway's book, after the gateway before it kept *rows*."""
    state = _Ref()
    _world, book = _started(*rows)
    list_events._BOOKS[state] = book
    assert list_events.save_book(state)
    return list_events._Book()


def _compare(world: _World, book: Any, *, partial: bool) -> None:
    list_events._compare(
        book, OWNER_ID, [dict(r) for r in world.rows], dict(world.slots), partial=partial
    )


@pytest.mark.asyncio
async def test_restart_queued_partial_list_reopens_every_saved_chat(log, tmp_path) -> None:
    from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events

    _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    state = _State(world)
    list_events.serve(state)
    gate = asyncio.Event()

    async def slow() -> None:
        await gate.wait()

    blocker = asyncio.get_running_loop().create_task(slow())
    turn_events._NEWEST[state] = blocker
    try:
        state.slot_list_rebuilding = True
        list_events.observe(state, state.serialize_slots())
        list_events._compare_waiting(state)
        first = turn_events._NEWEST[state]
        world.put(_row("c2", 2))
        state.slot_list_rebuilding = False
        list_events.observe(state, state.serialize_slots())
        assert turn_events._NEWEST[state] is first
        assert len(list_events._WAITING[state].items) == 2
        assert not first.done()
    finally:
        gate.set()
        await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
    ]


def test_restart_reader_without_a_partial_observation_recovers_both_chats(log, tmp_path) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    # The reader lists during restore, while the gateway suspends list pushes.
    picture = _picture_of_list(world)
    cursor = log.events_after(OWNER_STREAM, 0, 0)["latest_seq"]
    world.put(_row("c2", 2))
    _compare(world, book, partial=False)
    page = log.events_after(OWNER_STREAM, cursor, 1000)
    _apply(picture, page["events"])
    assert picture == _picture_of_list(world) == {_chat("c1"): "idle", _chat("c2"): "idle"}


@pytest.mark.parametrize("count", [3, 5])
def test_restart_all_saved_chats_are_created_once(log, tmp_path, count) -> None:
    rows = [_row(f"c{i}", i) for i in range(count)]
    book = _saved(log, tmp_path, *rows)
    world = _World(*rows)
    world.compare(book)
    expected = [("chat.created", {"chat": _chat(row["key"]), "status": "idle"}) for row in rows]
    assert _brief(_lines(log)) == expected
    assert not book.held
    world.compare(book)
    world.compare(book)
    assert _brief(_lines(log)) == expected


def test_restart_absent_saved_chat_only_closes_on_the_first_complete_list(log, tmp_path) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    world.compare(book)
    world.compare(book)
    assert _brief(_lines(log)) == [
        ("chat.closed", {"chat": _chat("c2")}),
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]
    assert not book.held


@pytest.mark.parametrize("turn", [None, 9])
def test_restart_turn_load_holds_every_saved_chat(log, tmp_path, turn) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1), _row("c2", 2))
    row = world.rows[0]
    list_events._turn(book, OWNER_ID, row, world.slots[row["key"]], turn)
    expected = [("chat.created", {"chat": _chat("c1"), "status": "idle"})]
    if turn is not None:
        expected.append(("chat.turn.started", {"chat": _chat("c1"), "turn": turn}))
    assert _brief(_lines(log)) == expected
    assert book.held == {_chat("c2")}
    world.compare(book)
    world.compare(book)
    assert _brief(_lines(log)) == expected + [
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
    ]
    assert not book.held


def test_a_partial_first_list_with_no_book_creates_chats_as_they_restore(log) -> None:
    book = list_events._Book()
    world = _World(_row("c1", 1))
    _compare(world, book, partial=True)
    world.put(_row("c2", 2))
    _compare(world, book, partial=True)
    _compare(world, book, partial=False)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
    ]


@pytest.mark.parametrize("partial", [True, False])
def test_a_chat_still_restoring_is_reopened_when_it_returns(log, tmp_path, partial) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    _compare(world, book, partial=True)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]
    assert book.held == {_chat("c2")}
    world.put(_row("c2", 2))
    _compare(world, book, partial=partial)
    _compare(world, book, partial=False)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c2"), "status": "idle"}),
    ]
    assert not book.held


def test_a_reader_of_a_partial_list_learns_an_unchanged_chat_restored_after_its_cursor(
    log, tmp_path
) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    _compare(world, book, partial=True)
    picture = _picture_of_list(world)
    cursor = log.events_after(OWNER_STREAM, 0, 0)["latest_seq"]
    assert picture == {_chat("c1"): "idle"}
    world.put(_row("c2", 2))
    _compare(world, book, partial=True)
    page = log.events_after(OWNER_STREAM, cursor, 1000)
    _apply(picture, page["events"])
    assert picture == _picture_of_list(world) == {_chat("c1"): "idle", _chat("c2"): "idle"}


@pytest.mark.parametrize("turn", [None, 9])
def test_a_turn_reopens_a_held_chat_before_naming_its_turn(log, tmp_path, turn) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    _compare(world, book, partial=True)
    row = _row("c2", 2, running=True)
    list_events._turn(book, OWNER_ID, row, _slot(), turn)
    expected = [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.created", {"chat": _chat("c2"), "status": "running"}),
    ]
    if turn is not None:
        expected.append(("chat.turn.started", {"chat": _chat("c2"), "turn": turn}))
    assert _brief(_lines(log)) == expected
    assert not book.held
    world.put(row)
    _compare(world, book, partial=False)
    assert _brief(_lines(log)) == expected


def test_held_chats_are_saved_as_rows_without_the_held_marker(log, tmp_path) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    _compare(_World(_row("c1", 1)), book, partial=True)
    state = _Ref()
    list_events._BOOKS[state] = book
    assert list_events.save_book(state)
    assert json.loads((tmp_path / list_events.BOOK_FILE).read_text(encoding="utf-8")) == book.rows
    assert list_events._Book().held == set()


def test_a_chat_closed_while_the_gateway_was_down_closes_once_the_restore_is_complete(
    log, tmp_path
) -> None:
    book = _saved(log, tmp_path, _row("c1", 1), _row("c2", 2))
    world = _World(_row("c1", 1))
    _compare(world, book, partial=True)
    _compare(world, book, partial=True)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]
    _compare(world, book, partial=False)
    _compare(world, book, partial=False)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.closed", {"chat": _chat("c2")}),
    ]
    assert not book.held


def test_a_partial_list_still_opens_and_changes_chats(log, tmp_path) -> None:
    book = _saved(log, tmp_path, _row("c1", 1))
    world = _World(_row("c1", 1, pending_approval=True), _row("c3", 3))
    _compare(world, book, partial=True)
    assert [kind for kind, _d in _brief(_lines(log))] == ["chat.created", "chat.created"]
    world.put(_row("c1", 1))
    _compare(world, book, partial=True)
    assert _brief(_lines(log))[-1] == (
        "chat.updated",
        {"chat": _chat("c1"), "changed": ["status"], "status": "idle"},
    )


@pytest.mark.asyncio
async def test_a_restore_that_never_completes_closes_its_tab_once_the_hold_deadline_clears_it(
    log, tmp_path
) -> None:
    # A tab whose rehydrate failed keeps ``slot_list_rebuilding`` set until
    # ``slot_list_hold._expire_slot_list_rebuild`` clears it at the deadline and
    # pushes a list; that list's comparison closes the tab, which the chat list no
    # longer shows either. Reopened from History, it is created again.
    _saved(log, tmp_path, _row("c1", 1), _row("lost", 2))
    world = _World(_row("c1", 1))
    state = _State(world)
    state.slot_list_rebuilding = True
    list_events.serve(state)
    for _ in range(3):
        list_events.observe(state, state.serialize_slots())
        await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
    ]
    state.slot_list_rebuilding = False  # the deadline's push
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    world.put(_row("lost", 2))
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.created", {"chat": _chat("c1"), "status": "idle"}),
        ("chat.closed", {"chat": _chat("lost")}),
        ("chat.created", {"chat": _chat("lost"), "status": "idle"}),
    ]


def test_the_deadline_path_pushes_a_list_after_it_clears_the_label() -> None:
    from kiro_crew.dashboard.state_parts import slot_list_hold

    source = inspect.getsource(slot_list_hold._expire_slot_list_rebuild)
    assert "_complete_slot_list_rebuild_if_ready(deadline_reached=True)" in source
    assert "self.push_slots_update()" in source


# -- a regenerated reply ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_regenerated_reply_starts_again_under_its_turn_number(log) -> None:
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    slot = world.slots["c1"]
    slot._turn_generation = 1
    list_events.publish_turn_started(state, slot, 5)
    list_events.publish_turn_started(state, slot, 5)  # a retry inside the same task
    slot._turn_generation = 2  # Regenerate runs the turn in a new task
    list_events.publish_turn_started(state, slot, 5)
    await _settle(state)
    assert _brief(_lines(log)) == [
        ("chat.turn.started", {"chat": _chat("c1"), "turn": 5}),
        ("chat.turn.started", {"chat": _chat("c1"), "turn": 5}),
    ]


def test_a_turn_end_in_a_chat_the_book_holds_reads_no_grant(log, monkeypatch) -> None:
    _world, book = _started(_row("c1", 1))
    calls: list[int] = []
    real = list_events._readers
    monkeypatch.setattr(list_events, "_readers", lambda: calls.append(1) or real())
    list_events._turn(book, OWNER_ID, _row("c1", 1), _slot(), None)
    assert calls == [] and _lines(log) == []


def test_an_empty_kept_book_is_believed(log, tmp_path) -> None:
    (tmp_path / list_events.BOOK_FILE).write_text("{}", encoding="utf-8")
    world = _World(_row("c1", 1))
    book = list_events._Book()
    world.compare(book)
    assert _brief(_lines(log)) == [("chat.created", {"chat": _chat("c1"), "status": "idle"})]


@pytest.mark.asyncio
async def test_a_list_after_the_shutdown_step_began_writes_nothing(log) -> None:
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)
    list_events.stop(state)
    world.put(_row("c2", 2))
    list_events.observe(state, state.serialize_slots())
    list_events.publish_turn_started(state, world.slots["c1"], 3)
    await _settle(state)
    assert _lines(log) == []
    assert log.events_after(OWNER_STREAM, 0, 1000)["latest_seq"] == 0


@pytest.mark.asyncio
async def test_a_write_that_fails_tells_every_reader_to_resync(log, monkeypatch) -> None:
    world, book = _started(_row("c1", 1))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    list_events.observe(state, state.serialize_slots())
    await _settle(state)

    def broken(_book: Any, _owner_id: str):
        raise RuntimeError("no models")

    monkeypatch.setattr(list_events, "_context", broken)
    list_events.publish_turn_started(state, world.slots["c1"], 3)
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, 0, 1000)


def test_a_turn_that_finds_an_unbelievable_book_tells_every_reader_to_resync(log, tmp_path) -> None:
    (tmp_path / list_events.BOOK_FILE).write_text("not json", encoding="utf-8")
    book = list_events._Book()
    list_events._turn(book, OWNER_ID, _row("c1", 1), _slot(key="c1"), 2)
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, 0, 1000)
    assert book.rows is None and not (tmp_path / list_events.BOOK_FILE).exists()


def test_a_grant_without_titles_gets_no_activity_only_line_from_a_running_rename(
    log, store, clock
) -> None:
    grant = _grant(store, clock, chat_titles=False)["grant_id"]
    world, book = _started(
        _row("c1", 1, running=True, last_activity_ts="2026-12-01T10:01:00+00:00")
    )
    world.put(
        _row("c1", 1, running=True, title="Renamed", last_activity_ts="2026-12-01T10:01:30+00:00")
    )
    world.compare(book)
    assert [data["changed"] for _k, data in _brief(_lines(log))] == [["title", "last_activity_at"]]
    assert _lines(log, grant) == []


# -- the first start's burst ----------------------------------------------------------------

#: How many chats the first-start test lists.
_MANY = 1000


def test_a_first_start_with_many_chats_keeps_a_recent_cursor_and_happens_once(
    log,
) -> None:
    from kiro_crew.dashboard.crew_api_event_records import MAX_FILE_BYTES

    # The stream already near full: what retention keeps is the newest half of it.
    # It takes some 35,000 filler lines. One announce gives the line's shape; the
    # filler lines are built from it and written in one store, which replaces that
    # line. An announce per line opens the growing file each time, and where
    # Windows Defender scans each open that filling alone passes the test timeout.
    # The burst under test below appends and syncs every event as the product does.
    filler = {"chat": "chat_" + "f" * 32, "turn": 1, "result": "completed"}
    log.announce("chat.turn.completed", None, keys=(OWNER_STREAM,), **filler)
    [shape] = log._lines(OWNER_STREAM)
    lines, size = [], 0
    while size < MAX_FILE_BYTES - 64 * 1024:
        line = {**shape, "seq": len(lines) + 1, "event_id": f"evt_{len(lines) + 1:032x}"}
        lines.append(line)
        size += len((json.dumps(line) + "\n").encode("utf-8"))
    log._store(OWNER_STREAM, lines)
    path = log.directory / f"{OWNER_STREAM}.jsonl"
    assert path.stat().st_size == size
    recent = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    assert recent == len(lines)  # every filler line was read back as an event
    before = path.stat().st_size

    world = _World(*(_row(f"m{i}", i % 60) for i in range(_MANY)))
    book = list_events._Book()
    world.compare(book)

    page = log.events_after(OWNER_STREAM, recent, 1000)  # no Resync: the cursor holds
    assert page["oldest_seq"] > 1  # retention dropped the oldest filler lines
    burst = [line for line in page["events"] if line["type"] == "chat.created"]
    assert len(burst) == _MANY
    sizes = [len((json.dumps(line) + "\n").encode("utf-8")) for line in burst]
    assert sum(sizes) < MAX_FILE_BYTES // 2
    print(
        json.dumps(
            {
                "chats": _MANY,
                "burst_bytes": sum(sizes),
                "line_bytes_max": max(sizes),
                "stream_bytes_before": before,
                "stream_bytes_after": path.stat().st_size,
                "max_file_bytes": MAX_FILE_BYTES,
            }
        )
    )

    # A second start upserts each saved chat once, and later lists write none.
    state = _Ref()
    list_events._BOOKS[state] = book
    assert list_events.save_book(state)
    latest = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    fresh = list_events._Book()
    world.compare(fresh)
    page = log.events_after(OWNER_STREAM, latest, 1000)
    assert _brief(page["events"]) == _brief(burst)
    world.compare(fresh)
    assert log.events_after(OWNER_STREAM, page["latest_seq"], 1000)["events"] == []


def test_keeping_the_book_of_a_state_with_no_weak_reference_keeps_nothing(log) -> None:
    # A test app's state is often a plain namespace; the shutdown step still runs.
    assert list_events.save_book(SimpleNamespace(owner_id=OWNER_ID)) is True
    list_events.stop(SimpleNamespace())
