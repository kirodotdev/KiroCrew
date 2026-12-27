"""After a restart the slot index reads no header the last process already proved.

A 20,000-session home made the first ``session_units_by_slot`` after a restart read
every unit's header on a pool thread, which held the GIL and stalled the event loop
8.1 s (a 2000-session ramp). The proved rows are kept in a file beside the unit root,
so the next process reads one file and only the headers of units new since.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.crew_log import slot_index_file, store, store_units
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.crew_log.store import CrewLog

# The slot-index file is Runtime Fabric behaviour.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _restart(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a new gateway process starts with: no index in memory."""
    monkeypatch.setattr(store_units, "_slot_index", None)
    monkeypatch.setattr(store, "_PROVED_ROWS", [None])
    monkeypatch.setattr(store, "_SLOT_INDEX_TRUST", [None])


def _counting(monkeypatch: pytest.MonkeyPatch) -> "list[str]":
    reads: "list[str]" = []
    real = store_units._proved_header

    def counted(directory: Path):
        reads.append(directory.name)
        return real(directory)

    monkeypatch.setattr(store, "_proved_header", counted)
    return reads


def test_a_restart_reads_only_the_headers_of_units_new_since(monkeypatch) -> None:
    monkeypatch.setattr(slot_index_file, "WRITE_AFTER_READS", 2)
    store.crew_log_root(KIND_SESSION).mkdir(parents=True, exist_ok=True)
    for i in range(5):
        CrewLog.create(KIND_SESSION, f"sess-{i}", owner="o", agent="kirocrew", slot=f"chat-{i % 2}")
    _restart(monkeypatch)
    first = store_units.session_units_by_slot()
    assert sum(len(units) for units in first.values()) == 5

    _restart(monkeypatch)
    CrewLog.create(KIND_SESSION, "sess-new", owner="o", agent="kirocrew", slot="chat-0")
    reads = _counting(monkeypatch)
    again = store_units.session_units_by_slot()
    assert len(reads) == 1, reads
    assert again["chat-0"][-1] == "sess-new"
    assert {k: v for k, v in again.items() if k != "chat-0"} == {
        k: v for k, v in first.items() if k != "chat-0"
    }


def _grow_one_at_a_time(first: int, last: int) -> None:
    """One new unit, then one listing, as chats started minutes apart make them."""
    for i in range(first, last):
        CrewLog.create(KIND_SESSION, f"sess-g{i}", owner="o", agent="kirocrew", slot=f"chat-{i}")
        assert store_units.session_units_by_slot()[f"chat-{i}"] == (f"sess-g{i}",)


def test_units_added_one_per_listing_are_kept_too(monkeypatch) -> None:
    """The rows the file lacks are counted across listings, so a restart reads back
    fewer than ``WRITE_AFTER_READS`` headers however slowly the units came."""
    monkeypatch.setattr(slot_index_file, "WRITE_AFTER_READS", 3)
    store.crew_log_root(KIND_SESSION).mkdir(parents=True, exist_ok=True)
    _restart(monkeypatch)
    _grow_one_at_a_time(0, 7)

    _restart(monkeypatch)
    reads = _counting(monkeypatch)
    assert len(store_units.session_units_by_slot()) == 7
    assert len(reads) == 1, reads

    # The one row read back still counts towards the next write.
    _grow_one_at_a_time(7, 9)
    _restart(monkeypatch)
    reads.clear()
    assert len(store_units.session_units_by_slot()) == 9
    assert reads == []


def test_a_failed_write_is_tried_again_at_the_next_new_unit(monkeypatch) -> None:
    from kiro_crew import atomic_write

    monkeypatch.setattr(slot_index_file, "WRITE_AFTER_READS", 3)
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    _restart(monkeypatch)
    with monkeypatch.context() as full_disk:

        def refused(*_args, **_kwargs):
            raise OSError("no space left on device")

        full_disk.setattr(atomic_write, "atomic_write", refused)
        _grow_one_at_a_time(0, 3)
    assert not slot_index_file.path_for(root).exists()

    _grow_one_at_a_time(3, 4)
    _restart(monkeypatch)
    reads = _counting(monkeypatch)
    assert len(store_units.session_units_by_slot()) == 4
    assert reads == []


def test_a_file_for_another_root_is_not_used(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(slot_index_file, "WRITE_AFTER_READS", 1)
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    CrewLog.create(KIND_SESSION, "sess-a", owner="o", agent="kirocrew", slot="chat-a")
    _restart(monkeypatch)
    store_units.session_units_by_slot()
    path = slot_index_file.path_for(root)
    assert path.is_file()
    assert slot_index_file.load(root, ("other", 0, 0)) == {}


def test_a_damaged_file_reads_every_header(monkeypatch) -> None:
    monkeypatch.setattr(slot_index_file, "WRITE_AFTER_READS", 1)
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    CrewLog.create(KIND_SESSION, "sess-a", owner="o", agent="kirocrew", slot="chat-a")
    _restart(monkeypatch)
    store_units.session_units_by_slot()
    slot_index_file.path_for(root).write_text("{not json", encoding="utf-8")
    _restart(monkeypatch)
    reads = _counting(monkeypatch)
    assert store_units.session_units_by_slot() == {"chat-a": ("sess-a",)}
    assert len(reads) == 1


def test_off_no_slot_index_file_is_written_or_read(monkeypatch) -> None:
    """Main lists the root one caller at a time and keeps no file beside it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(slot_index_file, "WRITE_AFTER_READS", 1)

    def no_file(*_args, **_kwargs):
        raise AssertionError("the slot-index file is runtime fabric only")

    monkeypatch.setattr(slot_index_file, "load", no_file)
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        CrewLog.create(KIND_SESSION, f"sess-o{i}", owner="o", agent="kirocrew", slot="chat-o")
    _restart(monkeypatch)
    assert len(store_units.session_units_by_slot()["chat-o"]) == 3
    assert not slot_index_file.path_for(root).exists()
