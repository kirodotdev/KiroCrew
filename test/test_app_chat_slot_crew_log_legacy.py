"""``read_log(..., legacy=True)``: a former built-in reads back the ledger it wrote before the seam.

A former built-in kept its worker's record as entries of a core type of its own
(Issue Radar's crews' ``radar/recorded``) before ``ctx.chat_slots`` had a crew log
(App Kit seam level 30), and that seam returns only ``app:<name>/`` entries. Its pin row
may name those types (``legacyLogEntryTypes``, seam level 53). What these tests pin is
how narrow that read is: only the types the app's own row names, only as the gateway's
own writer signed them, only from the slot's own units; a row that cannot be read
refuses the read with one SEL denial row rather than answering a record without them;
an app with no such row reads exactly what it read before; and a cursor read under one
set of types does not continue under another.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from builtin_adoption_helpers import NAME, pin_row
from crew_log_type_helpers import minimal_data
from pin_table_helpers import install_pins

from kiro_crew import crew_log as lg
from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps import chat_slot_crew_log as seam
from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import emit_state
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import schema
from kiro_crew.dashboard.slot_ownership import APP_ISOLATION_SOURCE

APP = NAME
KEY = f"{APP}-crew-1"
UNIT = "acp-legacy-1"
LATER_UNIT = "acp-legacy-2"
LEGACY = "radar/recorded"
#: A crew-ledger update as the built-in's own writer appended one.
RADAR = {
    "crew_id": "c1",
    "owner": "o",
    "repo": "r",
    "number": 7,
    "event": "claimed #7",
    "event_kind": "claim",
}
OWN = (f"app:{APP}/recorded", f"app:{APP}", {"n": 1})
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home, crew log on, and no writer or pin-table state between tests."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()
    pins_mod.load_adoption_pins.cache_clear()
    yield
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()
    pins_mod.load_adoption_pins.cache_clear()


@pytest.fixture
def log(monkeypatch):
    """Every SEL row the host's isolation writer records."""
    rows: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr("kiro_crew.dashboard.slot_ownership.sel", lambda: recorder)
    return rows


def _denials(rows: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return [
        (row["caller"], row["operation"], row.get("source", ""), row.get("error", ""))
        for row in rows
        if row.get("outcome") == "denied"
    ]


def _pins(monkeypatch, tmp_path, **overrides: Any) -> None:
    install_pins(
        monkeypatch, tmp_path / "pins.json", [pin_row("a" * 40, "b" * 64, "c" * 64, **overrides)]
    )


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.linked_session_key = ""


class _Sessions:
    def __init__(self, unit: str = UNIT) -> None:
        self.unit = unit

    def get_provider(self, session_key: str) -> Any:
        if not self.unit or session_key != f"dashboard:{KEY}":
            return None
        return SimpleNamespace(session_id=self.unit)


class _Saved:
    def get_metadata(self, _history_key: str) -> dict[str, Any] | None:
        return None


class _State:
    def __init__(self, *slots: _Slot, unit: str = UNIT) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self.sessions = _Sessions(unit)
        self.conversation_log = _Saved()

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


def _unit(unit: str = UNIT, *, slot: str = KEY, entries: tuple[tuple[str, str, dict], ...] = ()):
    """Create one session crew log headed by *slot*, append *entries*, release its lease.

    A legacy entry is planted as the earlier build that still owned its domain wrote it:
    this one retired the type (``RETIRED_SESSION_ENTRY_TYPES``) and refuses its append.
    """
    handle = CrewLog.create(lg.KIND_SESSION, unit, owner="owner", agent="kirocrew", slot=slot)
    owned = schema.TYPE_OWNERSHIP[lg.KIND_SESSION] | {LEGACY.split("/", 1)[0]}
    try:
        with pytest.MonkeyPatch.context() as earlier_build:
            earlier_build.setitem(schema.TYPE_OWNERSHIP, lg.KIND_SESSION, owned)
            for entry_type, src, data in entries:
                handle.append(entry_type, data, src=src, ignorable=src.startswith("app:"))
    finally:
        handle.release_ownership()


def _read(state: _State | None = None, **kwargs: Any) -> seam.SlotLogRead:
    return _run(ChatSlotSDK(APP).read_log(state or _State(_Slot()), KEY, **kwargs))


def _seen(read: seam.SlotLogRead) -> list[tuple[str, str, dict]]:
    return [(entry.legacy_type, entry.action, entry.data) for entry in read.entries]


# ── the pin row ─────────────────────────────────────────────────────────────


def _parse(**overrides: Any) -> dict[str, Any]:
    row = pin_row("a" * 40, "b" * 64, "c" * 64, **overrides)
    return pins_mod.parse_adoption_pins({"schemaVersion": 1, "pins": [row]})


def test_a_row_carries_its_legacy_log_entry_types():
    pins = _parse(legacyLogEntryTypes=[LEGACY, "ledger/recorded"])
    assert pins[NAME].legacy_log_entry_types == (LEGACY, "ledger/recorded")
    assert _parse()[NAME].legacy_log_entry_types == ()


@pytest.mark.parametrize(
    "value",
    [
        pytest.param([], id="empty"),
        pytest.param([LEGACY] * 2, id="duplicated"),
        pytest.param([f"x{i}/recorded" for i in range(5)], id="more-than-four"),
        pytest.param([f"app:{NAME}/recorded"], id="an-app-guest-type"),
        pytest.param(["radar"], id="no-action"),
        pytest.param(["Radar/recorded"], id="not-lowercase"),
        pytest.param(["radar/recorded/x"], id="two-slashes"),
        pytest.param([7], id="not-a-string"),
        pytest.param(LEGACY, id="not-a-list"),
    ],
)
def test_a_malformed_legacy_log_entry_types_list_drops_the_row(value):
    assert _parse(legacyLogEntryTypes=value) == {}


def test_the_reader_answers_the_rows_types_and_none_without_a_row(monkeypatch, tmp_path):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    assert pins_mod.legacy_log_entry_types(NAME) == (LEGACY,)
    assert pins_mod.legacy_log_entry_types("another-app") == ()


@pytest.mark.parametrize("damage", ["absent", "not-json", "unknown-schema", "row-dropped"])
def test_the_reader_fails_closed_on_a_table_or_row_it_cannot_read(monkeypatch, tmp_path, damage):
    path = tmp_path / "pins.json"
    if damage == "row-dropped":
        _pins(monkeypatch, tmp_path, legacyLogEntryTypes=["not a type"])
    else:
        install_pins(monkeypatch, path, [])
        if damage == "absent":
            path.unlink()
        elif damage == "not-json":
            path.write_text("{", encoding="utf-8")
        else:
            path.write_text('{"schemaVersion": 99, "pins": []}', encoding="utf-8")
        pins_mod.load_adoption_pins.cache_clear()
    with pytest.raises(pins_mod.PinTableUnreadable):
        pins_mod.legacy_log_entry_types(NAME)
    # The prefixes keep failing toward none, as before.
    assert pins_mod.legacy_slot_key_prefixes(NAME) == ()


# ── the read ────────────────────────────────────────────────────────────────


def _planted() -> None:
    _unit(
        entries=(
            (LEGACY, emit_state._SRC_GATEWAY, RADAR),
            OWN,
            (LEGACY, "acp", RADAR),
            ("turn/started", emit_state._SRC_GATEWAY, minimal_data("session", "turn/started")),
        )
    )


def test_a_legacy_read_returns_the_gateway_signed_entries_of_the_rows_types(
    monkeypatch, tmp_path, log
):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    _planted()
    read = _read(legacy=True)
    # In log order; the same type signed by any other writer is passed by.
    assert _seen(read) == [(LEGACY, "recorded", RADAR), ("", "recorded", {"n": 1})]
    assert [entry.unit for entry in read.entries] == [UNIT, UNIT]
    assert read.cursor.legacy == (LEGACY,)
    assert read.restarted is True and read.complete is True
    assert _denials(log) == []


def test_a_read_without_legacy_returns_only_the_apps_own(monkeypatch, tmp_path, log):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    _planted()
    assert _seen(_read()) == [("", "recorded", {"n": 1})]
    assert _denials(log) == []


@pytest.mark.parametrize("row", ["no-row", "no-types"])
def test_an_app_whose_row_names_no_type_reads_nothing_more(monkeypatch, tmp_path, log, row):
    if row == "no-row":
        install_pins(monkeypatch, tmp_path / "pins.json", [])
    else:
        _pins(monkeypatch, tmp_path)
    _planted()
    read = _read(legacy=True)
    assert _seen(read) == [("", "recorded", {"n": 1})]
    assert read.cursor.legacy == ()
    assert _denials(log) == []


def test_another_apps_row_names_no_type_for_this_app(monkeypatch, tmp_path):
    install_pins(
        monkeypatch,
        tmp_path / "pins.json",
        [pin_row("a" * 40, "b" * 64, "c" * 64, name="other-former", legacyLogEntryTypes=[LEGACY])],
    )
    _planted()
    assert _seen(_read(legacy=True)) == [("", "recorded", {"n": 1})]


def test_an_unreadable_pin_table_refuses_a_legacy_read_and_records_it(monkeypatch, tmp_path, log):
    path = tmp_path / "pins.json"
    install_pins(monkeypatch, path, [])
    path.write_text("{", encoding="utf-8")
    pins_mod.load_adoption_pins.cache_clear()
    _planted()
    with pytest.raises(seam.ChatSlotLogError) as exc:
        _read(legacy=True)
    assert exc.value.code == seam.CODE_UNREADABLE
    assert _denials(log) == [
        (APP, seam.READ_OPERATION, APP_ISOLATION_SOURCE, seam.LEGACY_TYPES_UNREADABLE)
    ]
    # A read that does not ask for the legacy entries is not touched by the table.
    assert _seen(_read()) == [("", "recorded", {"n": 1})]


def test_a_slot_the_app_does_not_own_is_refused_as_before_the_pin_row(monkeypatch, tmp_path, log):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    _planted()
    with pytest.raises(ChatSlotRefused):
        _read(_State(_Slot(app=f"{APP}-tools")), legacy=True)
    assert _denials(log) == [
        (APP, seam.READ_OPERATION, APP_ISOLATION_SOURCE, "app does not own this slot")
    ]


def test_legacy_entries_are_read_across_the_slots_units_in_succession(monkeypatch, tmp_path):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    _unit(UNIT, entries=((LEGACY, emit_state._SRC_GATEWAY, RADAR),))
    _unit(LATER_UNIT, entries=((LEGACY, emit_state._SRC_GATEWAY, {**RADAR, "number": 8}), OWN))
    _unit(
        "acp-elsewhere", slot=f"{APP}-crew-2", entries=((LEGACY, emit_state._SRC_GATEWAY, RADAR),)
    )
    read = _read(_State(_Slot(), unit=LATER_UNIT), legacy=True)
    assert [
        (entry.unit, entry.data.get("number", entry.data.get("n"))) for entry in read.entries
    ] == [
        (UNIT, 7),
        (LATER_UNIT, 8),
        (LATER_UNIT, 1),
    ]


def test_a_cursor_continues_under_its_own_set_and_restarts_under_another(monkeypatch, tmp_path):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    _planted()
    first = _read(legacy=True)
    again = _read(legacy=True, since=first.cursor)
    assert (again.entries, again.restarted) == ((), False)
    plain = _read(since=first.cursor)
    assert plain.restarted is True
    assert _seen(plain) == [("", "recorded", {"n": 1})]
    back = _read(legacy=True, since=plain.cursor)
    assert back.restarted is True
    assert len(back.entries) == 2


@pytest.mark.parametrize("value", [1, "yes", None])
def test_legacy_must_be_a_bool(value):
    _unit()
    with pytest.raises(ValueError):
        _read(legacy=value)


def test_an_append_still_writes_only_the_apps_own_type(monkeypatch, tmp_path):
    _pins(monkeypatch, tmp_path, legacyLogEntryTypes=[LEGACY])
    _unit()
    with pytest.raises(ValueError):
        _run(ChatSlotSDK(APP).append_log_entry(_State(_Slot()), KEY, LEGACY, dict(RADAR)))
