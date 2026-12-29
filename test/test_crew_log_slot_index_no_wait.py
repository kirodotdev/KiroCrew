"""A read of the slot index does not queue behind a listing it would not learn from.

For a racy window after any change to the unit root, ``session_units_by_slot`` lists
the root again to confirm its first listing, under ``_SLOT_INDEX_BUILD``. Chat-turn
prompt builds read the index, so a read must not queue behind that listing.

These tests pin what a read does: one that finds a map listed under the root's
current stat takes it while another caller confirms, and one that waited takes the map
the listing it waited behind saved under the stat it then reads. A read after this
process created, moved or removed a unit waits for a listing that began after that
change. A root stat that a change could leave equal is a stub, never the
filesystem's. A validating (``strict``) caller still waits and lists. No test waits on
a clock or a thread: the lock is a stand-in that says what each caller asked of it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew.crew_log import store, store_units
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.crew_log.store import CrewLog

SLOT = "chat-no-wait"


def _root() -> Path:
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _create(unit_id: str) -> None:
    CrewLog.create(KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=SLOT)


@pytest.fixture
def listings(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every ``os.listdir`` of the session unit root while the test runs."""
    root = _root()
    seen: list[str] = []
    real_listdir = os.listdir

    def counting_listdir(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if Path(path) == root:
            seen.append("listdir")
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", counting_listdir)
    monkeypatch.setattr(store, "_slot_index", None)
    yield seen


class _BusyLock:
    """A listing lock another caller holds: a try fails, and each wait is recorded.

    *on_wait* runs where a real wait would end, standing in for the other caller's
    listing completing first.
    """

    def __init__(self, on_wait: "object" = None) -> None:
        self.tries = 0
        self.waits = 0
        self._on_wait = on_wait

    def acquire(self, blocking: bool = True) -> bool:
        if blocking:
            self.__enter__()
            return True
        self.tries += 1
        return False

    def release(self) -> None:
        pass

    def __enter__(self) -> None:
        self.waits += 1
        if callable(self._on_wait):
            self._on_wait()

    def __exit__(self, *exc: object) -> None:
        pass


def test_a_read_takes_the_map_listed_under_this_stat_while_another_caller_confirms_it(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(3):
        _create(f"acp-unconfirmed-{index}")
    first = store.session_units_by_slot()
    assert len(first[SLOT]) == 3
    assert len(listings) == 1
    trust = store_units._SLOT_INDEX_TRUST[0]
    assert trust is not None and not trust[3], "the first listing is not yet confirmed"

    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert store.session_units_by_slot() == first
    assert store.session_units_for_slot(SLOT) == first[SLOT]
    assert busy.waits == 0, "a read must not queue behind the confirming listing"
    assert len(listings) == 1, "a read that took the listed map must not list the root"


def test_a_validating_read_still_waits_for_the_listing(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _create("acp-strict")
    store.session_units_by_slot()
    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert store.session_units_for_slot(SLOT, strict=True) == ("acp-strict",)
    assert busy.waits == 1
    assert len(listings) == 2, "a validating read lists the root itself"


def test_a_read_after_a_change_waits_for_a_listing_that_sees_it(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    stamp = ["before"]
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), stamp[0]))
    _create("acp-before")
    store.session_units_by_slot()
    # As if another process made it: this process does not count the create, so only
    # the root's changed stat tells the read its map is old.
    monkeypatch.setattr(store, "_note_local_unit_change", lambda: None)
    _create("acp-after")
    stamp[0] = "after"
    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert set(store.session_units_for_slot(SLOT)) == {"acp-before", "acp-after"}
    assert busy.tries == 0, "a map listed under an older stat is never taken without a wait"
    assert busy.waits == 1


def test_a_caller_that_waited_takes_the_listing_it_waited_behind(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(3):
        _create(f"acp-waited-{index}")
    root = _root()

    def another_caller_lists() -> None:
        store_units._list_slot_index(
            root, store_units._root_stat_key(root), store_units._monotonic_ns(), strict=False
        )

    busy = _BusyLock(on_wait=another_caller_lists)
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    answer = store.session_units_by_slot()
    assert len(answer[SLOT]) == 3
    assert busy.waits == 1
    assert len(listings) == 1, "only the listing waited behind, not a second one after it"


def test_a_caller_lists_itself_after_a_listing_that_began_before_its_own_create(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coarse-timestamp filesystem: the caller's own create leaves the root's stat equal.

    The listing the caller waits behind read the root before that create landed, so its
    map cannot hold the new unit even though it was taken under the stat the caller reads.
    """
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), "one tick"))
    _create("acp-older")
    root = _root()
    names_before_the_create = sorted(os.listdir(root))
    listings.clear()
    real_listdir = os.listdir

    def names_read_before_the_create(path: str = ".") -> list[str]:
        if os.fspath(path) != os.fspath(root):
            return real_listdir(path)
        # The create lands while this listing is in flight, after it read the root.
        _create("acp-mine")
        return list(names_before_the_create)

    def a_listing_begun_before_the_caller_ends() -> None:
        monkeypatch.setattr(os, "listdir", names_read_before_the_create)
        store_units._list_slot_index(
            root, store_units._root_stat_key(root), store_units._monotonic_ns(), strict=False
        )
        monkeypatch.setattr(os, "listdir", real_listdir)

    busy = _BusyLock(on_wait=a_listing_begun_before_the_caller_ends)
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert set(store.session_units_for_slot(SLOT)) == {"acp-older", "acp-mine"}
    assert busy.waits == 1
    assert len(listings) == 1, "the caller lists the root itself"


def test_a_read_after_this_process_creates_a_unit_waits_for_a_listing_that_sees_it(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The creator's own next read sees its unit even when the root's stat did not move.

    A create inside one timestamp tick can leave the stat equal (NTFS keeps a
    directory's nlink and ctime still), so the map listed under that stat is short of
    the unit. The read must wait and list rather than take it while another caller
    holds the lock.
    """
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), "one tick"))
    _create("acp-older")
    assert store.session_units_for_slot(SLOT) == ("acp-older",)
    _create("acp-mine")
    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert set(store.session_units_for_slot(SLOT)) == {"acp-older", "acp-mine"}
    assert busy.tries == 0, "a map listed before this process's own create is not taken"
    assert busy.waits == 1
    assert len(listings) == 2


def test_a_caller_lists_itself_after_a_listing_it_waited_behind_failed(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing that could not scan the root saved no map, so the waiter lists itself."""
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), "one tick"))
    _create("acp-older")
    assert store.session_units_for_slot(SLOT) == ("acp-older",)
    _create("acp-mine")
    root = _root()
    real_listdir = os.listdir

    def a_listing_that_cannot_scan(path: "os.PathLike[str] | str" = ".") -> list[str]:
        raise OSError("scan refused")

    def another_caller_fails_to_list() -> None:
        monkeypatch.setattr(os, "listdir", a_listing_that_cannot_scan)
        assert store_units._list_slot_index(root, None, 0, strict=False) == {}
        monkeypatch.setattr(os, "listdir", real_listdir)

    busy = _BusyLock(on_wait=another_caller_fails_to_list)
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert set(store.session_units_for_slot(SLOT)) == {"acp-older", "acp-mine"}
    assert busy.waits == 1


def test_a_read_after_this_process_removes_a_unit_waits_for_a_listing_without_it(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), "one tick"))
    _create("acp-kept")
    _create("acp-removed")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-kept", "acp-removed"}
    assert store.remove_unit(KIND_SESSION, "acp-removed", guard=lambda _dir: True) == (
        store.REMOVE_REMOVED
    )
    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert store.session_units_for_slot(SLOT) == ("acp-kept",)
    assert busy.tries == 0, "a map listed before this process's own removal is not taken"
    assert busy.waits == 1


def test_a_read_after_this_process_moves_a_unit_out_waits_for_a_listing_without_it(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "_root_stat_key", lambda root: (str(root), "one tick"))
    _create("acp-kept")
    _create("acp-staged")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-kept", "acp-staged"}
    target = store.crew_log_trash_root() / "batch-1" / "uid-1" / "acp-staged"
    assert store.stage_unit(KIND_SESSION, "acp-staged", target) == store.REMOVE_REMOVED
    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)

    assert store.session_units_for_slot(SLOT) == ("acp-kept",)
    assert busy.tries == 0, "a map listed before this process's own move is not taken"
    assert busy.waits == 1
