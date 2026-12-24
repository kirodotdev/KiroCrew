"""With the runtime fabric on, a slot-index read queues behind no listing it need not.

``test_crew_log_slot_index_no_wait`` pins the rule with the fabric off, on the listing
lock. With it on the callers share one listing instead (``fabric_store_units``), so the
same rule is pinned here on that listing's gate: a plain read takes the unconfirmed map
while another caller lists, and a strict read, a read choosing a write destination and a
read after this process's own create wait for a listing that starts after them. No test
waits on a clock or a thread: the gate is a stand-in whose wait ends the other listing.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from kiro_crew.crew_log import store, store_units
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.crew_log.store import CrewLog

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

SLOT = "chat-no-wait"


class _OtherListing(threading.Condition):
    """The gate while another caller lists: each wait is counted and ends that listing."""

    def __init__(self) -> None:
        super().__init__()
        self.waits = 0

    def wait(self, timeout: "float | None" = None) -> bool:
        self.waits += 1
        store_units._SLOT_SCAN_STATE["running"] = False
        return True


def _create(unit_id: str) -> None:
    CrewLog.create(KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=SLOT)


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _OtherListing:
    """One unit listed but not confirmed, under a root stat no later create moves."""
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), "one tick"))
    store.crew_log_root(KIND_SESSION).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(store, "_slot_index", None)
    _create("acp-older")
    assert store.session_units_for_slot(SLOT) == ("acp-older",)
    trust = store_units._SLOT_INDEX_TRUST[0]
    assert trust is not None and not trust[3], "the first listing is not yet confirmed"
    other = _OtherListing()
    monkeypatch.setattr(store, "_SLOT_SCAN_DONE", other)
    monkeypatch.setitem(store_units._SLOT_SCAN_STATE, "running", True)
    return other


def _listings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    root = store.crew_log_root(KIND_SESSION)
    seen: list[str] = []
    real_listdir = os.listdir

    def counting_listdir(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if Path(path) == root:
            seen.append("listdir")
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", counting_listdir)
    return seen


def test_a_read_takes_the_unconfirmed_map_while_another_caller_lists(
    gate: _OtherListing, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings = _listings(monkeypatch)
    assert store.session_units_for_slot(SLOT) == ("acp-older",)
    assert (gate.waits, listings) == (0, [])


def test_a_strict_read_waits_and_lists(
    gate: _OtherListing, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings = _listings(monkeypatch)
    assert store.session_units_for_slot(SLOT, strict=True) == ("acp-older",)
    assert (gate.waits, listings) == (1, ["listdir"])


def test_a_read_choosing_a_write_destination_waits_and_lists(
    gate: _OtherListing, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings = _listings(monkeypatch)
    with store_units.destination_reads():
        assert store.session_units_for_slot(SLOT) == ("acp-older",)
    assert (gate.waits, listings) == (1, ["listdir"])


def test_a_read_after_this_process_creates_a_unit_waits_and_sees_it(gate: _OtherListing) -> None:
    _create("acp-mine")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-older", "acp-mine"}
    assert gate.waits == 1
