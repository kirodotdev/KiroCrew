"""Legacy slot keys: a former built-in keeps reaching the slots it opened before ``ctx.chat_slots``.

A built-in that opened its worker slots under a prefix of its own (a crew's
``crew-<id>``) would lose them on moving to ``ctx.chat_slots``, whose keys are
``<app>-<id>``. Its pin row carries that prefix (App Kit seam level 24), and what these
tests pin is how narrow it is: only the app whose row froze it may spell a key under it,
a slot under it is the app's only when it carries the app's name, and ``open`` never
creates a slot under it, so a prefix that is not namespaced to the app opens no key
nobody gave it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from builtin_adoption_helpers import NAME, install_pins, pin_row

from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps.chat_slot_sdk import LEGACY_KEY_DENIED, ChatSlotRefused, ChatSlotSDK

LEGACY = "crew-"
KEY = f"{LEGACY}abc123"
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


@pytest.fixture(autouse=True)
def _fresh_cache():
    pins_mod.load_adoption_pins.cache_clear()
    yield
    pins_mod.load_adoption_pins.cache_clear()


@pytest.fixture
def legacy_row(tmp_path, monkeypatch):
    """A pin table whose fixture row froze ``crew-``."""
    install_pins(monkeypatch, tmp_path / "pins.json", [_row(legacySlotKeyPrefixes=[LEGACY])])


@pytest.fixture
def sel_rows(monkeypatch):
    """The app-isolation SEL rows the host's writer records, captured."""
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_ownership.sel",
        lambda: SimpleNamespace(log_api_access=lambda **row: rows.append(row)),
    )
    return rows


def _row(**overrides: Any) -> dict[str, Any]:
    return pin_row("a" * 40, "b" * 64, "c" * 64, **overrides)


def _parse(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return pins_mod.parse_adoption_pins({"schemaVersion": 1, "pins": rows})


class _Slot:
    def __init__(self, key: str, app: str | None) -> None:
        self.key = key
        if app is not None:
            self._app = app


class _Log:
    def __init__(self, owners: dict[str, str]) -> None:
        self.owners = owners

    def get_metadata(self, key: str) -> dict[str, Any]:
        for owned, app in self.owners.items():
            if key.endswith(owned):
                return {"app": app}
        return {}

    def delete_generation(self) -> int:
        return 0

    def delete_in_flight(self, key: str) -> bool:
        return False


class _State:
    def __init__(self, *slots: _Slot, owners: dict[str, str] | None = None) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self.conversation_log = _Log(owners or {})
        self.created: list[tuple[str, str]] = []

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "", **_fields: Any) -> _Slot:
        self.created.append((name, app))
        return self._slots.setdefault(name, _Slot(name, app))


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


# ── the pin row ─────────────────────────────────────────────────────────────


def test_a_row_carries_its_legacy_prefixes():
    pin = _parse([_row(legacySlotKeyPrefixes=["crew-", "worker-x-"])])[NAME]
    assert pin.legacy_slot_key_prefixes == ("crew-", "worker-x-")


def test_a_row_without_the_key_carries_none():
    assert _parse([_row()])[NAME].legacy_slot_key_prefixes == ()


@pytest.mark.parametrize(
    "value",
    [
        [],
        "crew-",
        ["crew"],
        ["Crew-"],
        ["crew--"],
        ["-crew-"],
        ["crew-", "crew-"],
        ["a-", "b-", "c-", "d-", "e-"],
        ["x" * 32 + "-"],
        [f"{NAME}-"],
        [f"{NAME}-worker-"],
        [7],
    ],
)
def test_a_malformed_prefix_list_drops_the_row(value):
    assert _parse([_row(legacySlotKeyPrefixes=value)]) == {}


def test_a_name_with_no_row_has_no_prefix(legacy_row):
    assert pins_mod.legacy_slot_key_prefixes("another-app") == ()


# ── the seam ────────────────────────────────────────────────────────────────


def test_only_the_app_whose_row_froze_a_prefix_may_spell_a_key_under_it(legacy_row):
    assert ChatSlotSDK(NAME).is_own_key(KEY)
    assert ChatSlotSDK(NAME).is_legacy_key(KEY)
    assert not ChatSlotSDK("another-app").is_own_key(KEY)
    assert not ChatSlotSDK(NAME).is_legacy_key(f"{NAME}-abc")
    assert ChatSlotSDK(NAME).is_own_key(f"{NAME}-abc")


def test_an_apps_own_key_is_never_legacy_even_under_a_prefix_that_starts_it(tmp_path, monkeypatch):
    install_pins(
        monkeypatch,
        tmp_path / "pins.json",
        [pin_row("a" * 40, "b" * 64, "c" * 64, name="crew-board", legacySlotKeyPrefixes=["crew-"])],
    )
    sdk = ChatSlotSDK("crew-board")
    assert sdk.is_own_key("crew-board-new") and not sdk.is_legacy_key("crew-board-new")
    assert sdk.is_legacy_key("crew-abc")
    state = _State()
    slot, created = _run(sdk.open(state, "crew-board-new"))
    assert created and state.created == [("crew-board-new", "crew-board")]


@pytest.mark.parametrize("key", [LEGACY, f"{LEGACY}a/b", f"{LEGACY}" + "x" * 400])
def test_a_legacy_key_keeps_the_id_grammar_and_the_length_bound(legacy_row, key):
    assert not ChatSlotSDK(NAME).is_own_key(key)


@pytest.mark.parametrize("owner", [None, "", "another-app"])
def test_a_slot_under_a_legacy_key_is_the_apps_only_when_stamped_with_its_name(legacy_row, owner):
    sdk = ChatSlotSDK(NAME)
    assert sdk.owns(_Slot(KEY, NAME))
    assert not sdk.owns(_Slot(KEY, owner))
    with pytest.raises(ChatSlotRefused):
        _run(sdk.open(_State(_Slot(KEY, owner)), KEY))


def test_open_reaches_the_live_slot_the_app_holds_under_a_legacy_key(legacy_row):
    slot = _Slot(KEY, NAME)
    state = _State(slot)
    assert _run(ChatSlotSDK(NAME).open(state, KEY)) == (slot, False)
    assert state.created == []


def test_open_never_creates_a_slot_under_a_legacy_key_nobody_holds(legacy_row, sel_rows):
    state = _State()
    with pytest.raises(ChatSlotRefused, match="legacy key"):
        _run(ChatSlotSDK(NAME).open(state, KEY))
    assert state.created == []
    assert [(row["operation"], row["error"]) for row in sel_rows] == [
        ("chat_slot_create", LEGACY_KEY_DENIED)
    ]


def test_open_reopens_a_legacy_key_whose_saved_transcript_is_the_apps(legacy_row, sel_rows):
    state = _State(owners={KEY: NAME})
    slot, created = _run(ChatSlotSDK(NAME).open(state, KEY))
    assert created
    assert state.created == [(KEY, NAME)]
    assert slot._app == NAME
    assert sel_rows == []


def test_open_refuses_a_legacy_key_whose_saved_transcript_is_someone_elses(legacy_row):
    state = _State(owners={KEY: "another-app"})
    with pytest.raises(ChatSlotRefused):
        _run(ChatSlotSDK(NAME).open(state, KEY))
    assert state.created == []


def test_slots_lists_the_apps_slots_under_either_prefix(legacy_row):
    legacy = _Slot(KEY, NAME)
    own = _Slot(f"{NAME}-new", NAME)
    foreign = _Slot(f"{LEGACY}zzz", "another-app")
    assert ChatSlotSDK(NAME).slots(_State(legacy, foreign, own)) == [legacy, own]


def test_an_unreadable_pin_table_admits_no_legacy_key(monkeypatch):
    def _broken(_name: str):
        raise OSError("table unreadable")

    monkeypatch.setattr(pins_mod, "adoption_pin", _broken)
    assert pins_mod.legacy_slot_key_prefixes(NAME) == ()
    assert not ChatSlotSDK(NAME).is_own_key(KEY)
