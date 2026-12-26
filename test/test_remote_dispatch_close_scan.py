"""The close sweep's scan reads only the boards whose item files changed.

``work_ledger.boards_with_pending_close`` runs on every work-ledger patrol tick of
every conductor here, and walks every board, closed items included. Reading each
item file on each tick made the sweep's 10 s bound pass on a busy home before the
scan returned, so no retired slot was ever closed. Pinned here:

* a second scan of an unchanged store reads no item file;
* a retire written after a scan is found by the next scan, and its destroy clears it;
* a directory that changed too recently to trust its stamp is walked again;
* a walk that could not read every file keeps no "no pending close";
* an answer naming more crews than the memo keeps is used whole and walked again,
  while one at the cap is kept;
* with remote dispatch off, the sweep reads nothing;
* a board with no pending close among many closed items answers no board.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew import work_ledger, work_ledger_remote
from kiro_crew.work_ledger_records import ConductorRecord, WorkItem
from kiro_crew.work_ledger_store import _write_record

#: An hour before the test runs, so every directory set to it reads settled.
_HOUR_NS = 3600 * 1_000_000_000

_RETIRED = {
    "worker_session_key": "peer-slot-1",
    "worker_instance_id": "crew-1",
    "branch": None,
    "state": "retired",
    "reason": "crew_unreachable",
    "retired_at": "2026-12-01T10:30:00+00:00",
    "destroyed_at": None,
}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def reads(monkeypatch) -> list[str]:
    """The item files the scan parses, by name.

    Patched through the facade, which writes every owner that binds the reader.
    """
    seen: list[str] = []
    real = work_ledger._read_json_record

    def _counting(path: Path, **kwargs):
        if path.parent.name == "items":
            seen.append(path.name)
        return real(path, **kwargs)

    monkeypatch.setattr(work_ledger, "_read_json_record", _counting)
    return seen


def _key(board: int) -> str:
    return f"chat-{board}-close-scan"


def _items_dir(board: int) -> Path:
    return work_ledger.conductor_dir(_key(board)) / "items"


def _write_item(board: int, index: int, *, binding: dict | None = None) -> None:
    item = WorkItem(
        item_id=f"it_{board:04x}{index:04x}",
        title="closed work",
        state="closed",
        verdict="accepted",
        created_at="2026-12-01T09:00:00+00:00",
        closed_at="2026-12-01T11:00:00+00:00",
    )
    if binding is not None:
        item.retired_bindings = [dict(binding)]
    # Through the store's own writer: a temp file and a rename, as every writer does.
    _write_record(_items_dir(board) / f"{item.item_id}.json", item.to_dict())


def _store(boards: int, items: int, *, pending: tuple[int, ...] = ()) -> None:
    for board in range(boards):
        directory = work_ledger.conductor_dir(_key(board))
        (directory / "items").mkdir(parents=True)
        record = ConductorRecord(slot_key=_key(board)).to_dict()
        _write_record(directory / "conductor.json", record)
        for index in range(items):
            binding = _RETIRED if board in pending and index == 0 else None
            _write_item(board, index, binding=binding)


def _settle(boards: int) -> None:
    """Date every items directory an hour back, as on a board nobody wrote lately."""
    for board in range(boards):
        stamp = os.stat(_items_dir(board)).st_mtime_ns - _HOUR_NS
        os.utime(_items_dir(board), ns=(stamp, stamp))


def test_a_second_scan_of_an_unchanged_store_reads_no_item_file(home, reads):
    _store(4, 6, pending=(2,))
    _settle(4)

    assert work_ledger.boards_with_pending_close() == [_key(2)]
    assert len(reads) == 4 * 6  # every board read whole, board 2 too: each crew is named
    reads.clear()

    assert work_ledger.boards_with_pending_close() == [_key(2)]
    assert reads == []


def test_a_retire_after_a_scan_is_found_and_its_destroy_clears_it(home, reads):
    _store(3, 5)
    _settle(3)
    assert work_ledger.boards_with_pending_close() == []

    _write_item(1, 3, binding=_RETIRED)
    reads.clear()
    assert work_ledger.boards_with_pending_close() == [_key(1)]
    # Only the board that changed was walked.
    assert len(reads) == 5 and all(name.startswith("it_0001") for name in reads)

    _write_item(1, 3, binding={**_RETIRED, "state": "destroyed"})
    assert work_ledger.boards_with_pending_close() == []


def test_a_directory_changed_inside_the_settle_margin_is_walked_again(home, reads, monkeypatch):
    _store(2, 3, pending=(0,))
    stamp = os.stat(_items_dir(1)).st_mtime_ns
    for board in range(2):
        os.utime(_items_dir(board), ns=(stamp, stamp))
    # The clock reads one second after the directories last changed.
    monkeypatch.setattr(work_ledger_remote, "time_ns", lambda: stamp + 1_000_000_000)

    assert work_ledger.boards_with_pending_close() == [_key(0)]
    reads.clear()
    assert work_ledger.boards_with_pending_close() == [_key(0)]
    assert len(reads) == 3 + 3


def test_a_walk_started_inside_the_settle_margin_is_not_cached(home, reads, monkeypatch):
    _store(1, 3)
    stamp = os.stat(_items_dir(0)).st_mtime_ns
    now = [stamp + 1_000_000_000]
    real = work_ledger._read_json_record

    def _advance_clock(path: Path, **kwargs):
        if path.parent.name == "items":
            now[0] = stamp + 3_000_000_000
        return real(path, **kwargs)

    monkeypatch.setattr(work_ledger_remote, "time_ns", lambda: now[0])
    monkeypatch.setattr(work_ledger, "_read_json_record", _advance_clock)
    assert work_ledger.boards_with_pending_close() == []

    reads.clear()
    assert work_ledger.boards_with_pending_close() == []
    assert len(reads) == 3


def test_a_walk_that_missed_a_file_is_not_kept_as_no_pending_close(home, monkeypatch):
    _store(1, 3)
    _write_item(0, 2, binding=_RETIRED)
    _settle(1)
    real = work_ledger._read_json_record
    missed: list[str] = []

    def _fails_once(path: Path, **kwargs):
        if path.name.endswith("0002.json") and not missed:
            missed.append(path.name)
            return None  # a transient read failure reads as an unreadable record
        return real(path, **kwargs)

    monkeypatch.setattr(work_ledger, "_read_json_record", _fails_once)
    assert work_ledger.boards_with_pending_close() == []
    assert missed
    # The same unchanged directory is read again, and the binding is found.
    assert work_ledger.boards_with_pending_close() == [_key(0)]


def test_an_answer_over_the_crew_cap_is_used_whole_and_not_kept(home, reads, monkeypatch):
    # Through the facade, which writes every owner. raising=False: on a tree without
    # the cap this test fails at the memo check below, not here.
    monkeypatch.setattr(work_ledger, "_PENDING_CLOSE_CREWS_MAX", 2, raising=False)
    _store(2, 3)
    for board, crews in ((0, 3), (1, 2)):  # board 0 over the cap, board 1 at it
        for index in range(crews):
            pair = {"worker_instance_id": f"crew-{index}", "worker_session_key": f"slot-{index}"}
            _write_item(board, index, binding={**_RETIRED, **pair})
    _settle(2)

    assert work_ledger.boards_with_pending_close() == [_key(0), _key(1)]
    kept = [crews for _stamp, crews in work_ledger_remote._PENDING_CLOSE_MEMO.values()]
    assert kept == [frozenset({"crew-0", "crew-1"})]
    reads.clear()

    # Only the board over the cap is read again, and its third crew is still named.
    assert work_ledger.boards_with_pending_close(lambda crew: crew == "crew-2") == [_key(0)]
    assert sorted(reads) == [f"it_0000{index:04x}.json" for index in range(3)]


def test_a_listing_failure_is_not_kept_as_no_pending_close(home):
    _store(1, 3, pending=(0,))
    _settle(1)
    items = _items_dir(0)
    real_scandir = os.scandir
    failed: list[Path] = []

    def _fails_once(path):
        if Path(path) == items and not failed:
            failed.append(items)
            raise PermissionError("listing denied")
        return real_scandir(path)

    with patch_on_this_thread("os.scandir", side_effect=_fails_once):
        assert work_ledger.boards_with_pending_close() == []
        assert failed == [items]
        # The unchanged directory is listed again after permissions recover.
        assert work_ledger.boards_with_pending_close() == [_key(0)]


def test_with_remote_dispatch_off_the_sweep_reads_no_item_file(home, reads, monkeypatch):
    from kiro_crew.dashboard.handlers import remote_puller

    _store(2, 3, pending=(1,))
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: False)
    assert remote_puller._boards_to_close(None) == []
    assert reads == []


def test_a_board_with_only_unretired_items_answers_no_board(home, reads):
    assert work_ledger.boards_with_pending_close() == []  # no ledger at all yet
    _store(2, 4)
    _settle(2)
    assert work_ledger.boards_with_pending_close() == []
    assert work_ledger.board_has_open_remote(_key(0)) is False
