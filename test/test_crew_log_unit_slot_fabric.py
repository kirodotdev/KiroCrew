"""Which chat a unit belongs to, and which units a chat has, from the slot index with the
fabric on.

The eager folder asks it for every entry type of every wake. A unit's header answers it,
and the slot index has read that header once already.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from crew_log_fold_eager_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolated_home,
    _memo_keys,
    _slot_log,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import (
    CrewLog,
    bus,
    eager,
    session_tree_projection,
    store,
    store_removal,
    store_units,
    unwatched_folds_fabric,
)
from kiro_crew.testing.wait import default_timeout


@pytest.fixture(autouse=True)
def _on(runtime_fabric_on):
    """Every case runs as a gateway started with the switch on."""


@pytest.fixture
def headers_read(monkeypatch) -> "list[str]":
    """The units whose header was read to learn their slot."""
    asked: "list[str]" = []
    real = store.unit_header_slot

    def reading(kind: str, unit_id: str) -> "str | None":
        asked.append(unit_id)
        return real(kind, unit_id)

    monkeypatch.setattr(store, "unit_header_slot", reading)
    return asked


def _remove(unit: str) -> None:
    eager.stop_for_tests()
    assert store_removal.remove_unit(lg.KIND_SESSION, unit, guard=lambda _dir: True) == "removed"


def test_the_folder_reads_no_header_of_a_unit_the_index_has_proved(headers_read):
    log = _slot_log("s-1", "chat-1")
    assert store_units.session_units_by_slot() == {"chat-1": ("s-1",)}
    for turn in (1, 2, 3):
        entry = log.append(
            "turn/completed", {"turn": turn, "stop_reason": "end_turn"}, src="gateway"
        )
        eager.note_commit(log.id, entry.type, entry.seq)
        assert eager.drain(default_timeout())
    assert headers_read == []


def test_before_the_first_listing_the_header_answers(headers_read):
    _slot_log("s-1", "chat-1")
    assert eager._slot_of("s-1") == "chat-1"
    assert headers_read == ["s-1"]


def test_a_unit_newer_than_the_index_is_found_by_its_header(headers_read):
    _slot_log("s-1", "chat-1")
    store_units.session_units_by_slot()
    _slot_log("s-2", "chat-2")
    assert eager._slot_of("s-2") == "chat-2"
    assert headers_read == ["s-2"]
    store_units.session_units_by_slot()
    assert eager._slot_of("s-2") == "chat-2"
    assert headers_read == ["s-2"]


def test_a_unit_that_names_no_slot_is_known_for_it_too(headers_read):
    CrewLog.create(lg.KIND_SESSION, "s-none", owner="o", agent="kirocrew")
    store_units.session_units_by_slot()
    assert eager._slot_of("s-none") == ""
    assert headers_read == []


def test_a_unit_made_again_answers_with_its_new_slot():
    _slot_log("s-1", "chat-1")
    store_units.session_units_by_slot()
    _remove("s-1")
    store_units.session_units_by_slot()
    assert eager._slot_of("s-1") == ""
    _slot_log("s-1", "chat-2")
    assert eager._slot_of("s-1") == "chat-2"


def test_an_index_of_another_home_answers_nothing(headers_read, monkeypatch, tmp_path):
    _slot_log("s-1", "chat-1")
    store_units.session_units_by_slot()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "other"))
    assert eager._slot_of("s-1") == ""
    _slot_log("s-1", "chat-2")
    assert eager._slot_of("s-1") == "chat-2"
    assert headers_read == ["s-1", "s-1"]


def test_an_index_that_was_dropped_answers_nothing(headers_read, monkeypatch):
    _slot_log("s-1", "chat-1")
    store_units.session_units_by_slot()
    monkeypatch.setattr(store_units, "_slot_index", None)
    assert eager._slot_of("s-1") == "chat-1"
    assert headers_read == ["s-1"]


@pytest.fixture
def slots_listed(monkeypatch) -> "Iterator[list[str]]":
    """The slots whose units the check for a fold nobody subscribes to had to list. Every
    chat here is one that a session created: no other waits for its first fold."""
    bus.reset_for_tests()
    bus.set_slot_folds_on_demand(True)
    unwatched_folds_fabric.set_unwatched(True)
    monkeypatch.setattr(session_tree_projection, "creator_of", lambda slot: "chat-lead")
    asked: "list[str]" = []
    real = unwatched_folds_fabric.session_units_for_slot

    def listing(slot: str) -> "tuple[str, ...]":
        asked.append(slot)
        return real(slot)

    monkeypatch.setattr(unwatched_folds_fabric, "session_units_for_slot", listing)
    yield asked
    bus.reset_for_tests()


def _turn(log: CrewLog) -> None:
    entry = log.append("turn/completed", {"turn": 1, "stop_reason": "end_turn"}, src="gateway")
    eager.note_commit(log.id, entry.type, entry.seq)
    assert eager.drain(default_timeout())


def test_the_units_of_a_slot_are_listed_only_for_a_unit_the_index_has_not_seen(slots_listed):
    first = _slot_log("s-1", "chat-1")
    _turn(first)
    assert slots_listed[:1] == ["chat-1"]
    slots_listed.clear()
    _turn(first)
    assert slots_listed == []
    _turn(_slot_log("s-2", "chat-1"))
    assert slots_listed[:1] == ["chat-1"]


def test_a_later_log_of_a_slot_is_known_from_the_index(slots_listed):
    _slot_log("s-1", "chat-1")
    later = _slot_log("s-2", "chat-1")
    store_units.session_units_by_slot()
    _turn(later)
    assert slots_listed == []
    assert ("chat-1", "workstreams") in _memo_keys(), "folded at once, as no first log is"
