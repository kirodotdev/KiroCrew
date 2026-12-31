"""The work ledger rebuild while retention removes a unit the rebuild is reading.

Retention removes a whole unit: every segment, in directory order, then its other files,
then the directory. A rebuild that meets any part of that removal answers "rebuild
again", never "unreadable" and never a board folded without the records it lost. A unit
folder retention left standing with no segment in it is residue, not a unit, so it
neither asks for a retry nor refuses every rebuild.
"""

from __future__ import annotations

import sys

import pytest
import work_ledger_projection_helpers
from crew_log_routes_helpers import _turn
from off_loop_helpers import off_loop
from work_ledger_projection_helpers import (
    ACCEPTANCE,
    CONDUCTOR,
    WORKER,
    _board,
    _real_units,
    _record,
)

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import eager, projection

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated = work_ledger_projection_helpers._isolated


async def _rolled_board(monkeypatch) -> str:
    """A board whose conductor unit holds its goal in ``log.jsonl`` and the rest in later
    segments, with the cached item removed so only the crew log holds the record."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    _real_units(monkeypatch)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1)
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    off_loop(lambda: _turn(projection.open_session_log("u-conductor"), 1))
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    item_id = body["item"]["item_id"]
    off_loop(lambda: _turn(projection.open_session_log("u-conductor"), 2))
    assert len(lg.segment_paths(lg.KIND_SESSION, "u-conductor")) >= 3
    wl.item_path(CONDUCTOR, item_id).unlink()
    return item_id


def _refused_as_changing(raised: pytest.ExceptionInfo) -> None:
    assert isinstance(raised.value, wl.WorkLedgerError), repr(raised.value)
    assert raised.value.code == wl.CODE_CREW_LOG_INCOMPLETE, raised.value
    assert "rebuild again" in str(raised.value), raised.value


@pytest.mark.asyncio
async def test_a_later_segment_removed_after_the_open_asks_for_a_rebuild(monkeypatch):
    """Retention unlinks segments in directory order, so a later segment can go after the
    open read the unit and before its read lists the segments. The rebuild is told to run
    again instead of rebuilding the board without that segment's records."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    item_id = await _rolled_board(monkeypatch)
    real_open = store.CrewLog.open

    def open_then_prune(kind, unit_id, **kwargs):
        handle = real_open(kind, unit_id, **kwargs)
        if unit_id == "u-conductor":
            for later in lg.segment_paths(kind, unit_id)[1:]:
                later.unlink()
        return handle

    monkeypatch.setattr(store.CrewLog, "open", open_then_prune)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    _refused_as_changing(raised)
    assert wl.read_work_item(CONDUCTOR, item_id) is None


@pytest.mark.asyncio
async def test_a_segment_removed_while_another_is_read_asks_for_a_rebuild(monkeypatch):
    """With later segments still in place, retention can unlink one segment while the open
    reads the newest one's tail. The rebuild is told to run again rather than that the
    crew log is unreadable."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    await _rolled_board(monkeypatch)
    scan_tail = store._scan_tail

    def prune_then_scan(path):
        head = lg.segment_paths(lg.KIND_SESSION, "u-conductor")[0]
        if path.parent == head.parent and head != path:
            head.unlink(missing_ok=True)
        return scan_tail(path)

    monkeypatch.setattr(store, "_scan_tail", prune_then_scan)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    _refused_as_changing(raised)


@pytest.mark.asyncio
async def test_a_header_segment_removed_as_the_unit_is_checked_asks_for_a_rebuild(
    monkeypatch,
):
    """Retention can unlink the header segment while the open checks whether the unit
    holds anything, with later segments still in place. The rebuild is told to run again
    rather than that the unit has no readable header."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    await _rolled_board(monkeypatch)
    has_content = store._has_content
    head = lg.segment_paths(lg.KIND_SESSION, "u-conductor")[0]
    pruned = []

    def prune_then_check(path):
        if path == head and not pruned and store.listing_held("u-conductor"):
            pruned.append(path)
            path.unlink()
        return has_content(path)

    monkeypatch.setattr(store, "_has_content", prune_then_check)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    assert pruned
    _refused_as_changing(raised)


@pytest.mark.asyncio
async def test_a_segment_removed_after_the_listing_and_before_the_read_asks_for_a_rebuild(
    monkeypatch,
):
    """Retention can unlink the header segment after the rebuild lists the unit and before
    any read reaches it, leaving the later segments in place. What the listing found is
    the record, so the rebuild is told to run again instead of folding the survivors."""
    from kiro_crew import crew_log as lg

    await _rolled_board(monkeypatch)
    bound_workers = wl._bound_workers

    def prune_then_bind(slot_key):
        lg.segment_paths(lg.KIND_SESSION, "u-conductor")[0].unlink()
        return bound_workers(slot_key)

    monkeypatch.setattr(wl, "_bound_workers", prune_then_bind)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    _refused_as_changing(raised)


@pytest.mark.asyncio
async def test_a_segment_removed_as_the_walk_checks_its_header_asks_for_a_rebuild(monkeypatch):
    """Retention can unlink a segment the walk is about to read between the walk finding it
    and reading its header. The rebuild is told to run again rather than that the crew log
    is unreadable."""
    from kiro_crew.crew_log import store

    await _rolled_board(monkeypatch)
    check = store._check_segment_provenance
    pruned = []

    def prune_then_check(path, **kwargs):
        if path.name != "log.jsonl" and not pruned and store.listing_held("u-conductor"):
            pruned.append(path)
            path.unlink()
        return check(path, **kwargs)

    monkeypatch.setattr(store, "_check_segment_provenance", prune_then_check)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    assert pruned
    _refused_as_changing(raised)


@pytest.mark.asyncio
async def test_a_unit_removed_after_the_fold_read_it_asks_for_a_rebuild(monkeypatch):
    """Retention can take a unit after the fold has read it whole and before the rebuild
    writes. The rebuild checks every unit it read once more, and is told to run again
    rather than write back records the store has dropped."""
    from kiro_crew import crew_log as lg

    await _rolled_board(monkeypatch)
    read_slot_projection = projection.read_slot_projection

    def read_then_prune(*args, **kwargs):
        folded = read_slot_projection(*args, **kwargs)
        lg.segment_paths(lg.KIND_SESSION, "u-conductor")[-1].unlink()
        return folded

    monkeypatch.setattr(projection, "read_slot_projection", read_then_prune)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    _refused_as_changing(raised)


def _leave_residue(unit_id: str, keep: tuple[str, ...]) -> None:
    """Retention removed every segment of *unit_id* and stopped short of the directory,
    leaving only the files named in *keep*."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    directory = store.crew_log_dir(lg.KIND_SESSION, unit_id)
    with eager.paused():
        for child in directory.iterdir():
            if child.name not in keep:
                child.unlink()
    if ".lock" in keep:
        (directory / ".lock").touch()


@pytest.mark.parametrize("keep", [(), (".lock",)], ids=["empty", "lock-only"])
@pytest.mark.parametrize("listed_before", [True, False], ids=["listed-before", "fresh"])
@pytest.mark.asyncio
async def test_a_unit_folder_left_with_no_segment_does_not_stop_the_rebuild(
    monkeypatch, keep, listed_before
):
    """Retention whose ``rmdir`` fails, or a removal that stopped after the segments,
    leaves a folder with no segment in it. It holds no record, so every rebuild after it
    goes ahead: it neither asks for a retry that meets the same folder again nor refuses
    the folder as a unit with an unreadable header."""
    from kiro_crew.crew_log import store

    _real_units(monkeypatch)
    item_id = await _board()
    if listed_before:
        wl.rebuild_from_projection(CONDUCTOR)
    else:
        monkeypatch.setattr(store, "_slot_index", None)
        monkeypatch.setattr(store, "_PROVED_ROWS", [None])
    _leave_residue("u-worker", keep)
    wl.item_path(CONDUCTOR, item_id).unlink()
    for _attempt in range(2):
        counts = wl.rebuild_from_projection(CONDUCTOR)
        assert counts["items"] == 1, counts
    assert wl.read_work_item(CONDUCTOR, item_id) is not None
    assert store.unprovable_session_units() == 0


@pytest.mark.asyncio
async def test_cached_empty_units_do_not_stop_a_rebuild_with_cold_succession(monkeypatch):
    """A cached slot map can still name residue after retention emptied its units. The
    rebuild drops empty and zero-byte residue before cold succession ordering reads it."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    _real_units(monkeypatch)
    item_id = await _board()
    for unit in ("u-empty", "u-zero"):
        del_handle = CrewLog.create(
            lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=WORKER
        )
        del del_handle
    assert set(store.session_units_for_slot(WORKER)) == {"u-worker", "u-empty", "u-zero"}
    _leave_residue("u-empty", ())
    _leave_residue("u-zero", ("log.jsonl",))
    with eager.paused():
        store.crew_log_dir(lg.KIND_SESSION, "u-zero").joinpath("log.jsonl").write_bytes(b"")
    monkeypatch.setattr(projection, "_NEWEST_UNITS", {})
    wl.item_path(CONDUCTOR, item_id).unlink()

    counts = wl.rebuild_from_projection(CONDUCTOR)

    assert counts["items"] == 1, counts
    assert wl.read_work_item(CONDUCTOR, item_id) is not None


@pytest.mark.asyncio
async def test_zero_byte_residue_in_an_unrelated_slot_does_not_stop_a_rebuild(monkeypatch):
    """The rebuild records only the slots it folds, so residue that a cached slot map
    still lists in another slot is first met when discovery opens it. A unit folder holding only an empty segment holds no
    record, so every rebuild goes ahead rather than asking for a retry that meets the
    same folder again."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    _real_units(monkeypatch)
    item_id = await _board()
    del_handle = CrewLog.create(
        lg.KIND_SESSION, "u-unrelated-zero", owner="raymond", agent="kirocrew", slot="unrelated"
    )
    del del_handle
    assert store.session_units_for_slot("unrelated") == ("u-unrelated-zero",)
    _leave_residue("u-unrelated-zero", ("log.jsonl",))
    with eager.paused():
        store.crew_log_dir(lg.KIND_SESSION, "u-unrelated-zero").joinpath("log.jsonl").write_bytes(
            b""
        )
    wl.item_path(CONDUCTOR, item_id).unlink()

    for _attempt in range(2):
        counts = wl.rebuild_from_projection(CONDUCTOR)
        assert counts["items"] == 1, counts
    assert wl.read_work_item(CONDUCTOR, item_id) is not None


@pytest.mark.asyncio
async def test_pre_check_skips_a_unit_emptied_after_its_second_header_read(monkeypatch):
    """Retention can empty an unprovable unit after the pre-check's second header read.
    The content recheck sees residue instead of asking the operator to repair it."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    _real_units(monkeypatch)
    item_id = await _board()
    del_handle = CrewLog.create(
        lg.KIND_SESSION, "u-precheck", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del del_handle
    directory = store.crew_log_dir(lg.KIND_SESSION, "u-precheck")
    proved_header = store._proved_header
    holds_no_segment = store._holds_no_segment
    header_reads = []
    content_checks = []

    def unreadable_header(candidate):
        if candidate == directory:
            header_reads.append(candidate)
            return None
        return proved_header(candidate)

    def emptied_after_second_read(candidate):
        if candidate == directory:
            content_checks.append(candidate)
            if len(content_checks) == 2:
                _leave_residue("u-precheck", ())
        return holds_no_segment(candidate)

    monkeypatch.setattr(store, "_proved_header", unreadable_header)
    monkeypatch.setattr(store, "_holds_no_segment", emptied_after_second_read)
    wl.item_path(CONDUCTOR, item_id).unlink()

    counts = wl.rebuild_from_projection(CONDUCTOR)

    assert len(header_reads) >= 2
    assert len(content_checks) >= 2
    assert counts["items"] == 1, counts
    assert wl.read_work_item(CONDUCTOR, item_id) is not None


@pytest.mark.asyncio
async def test_strict_listing_refuses_a_unit_emptied_after_its_header_retry(monkeypatch):
    """Retention can empty a child after strict listing selected its content and retried
    its header. That moving store asks for another rebuild instead of a plain refusal."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    await _rolled_board(monkeypatch)
    del_handle = CrewLog.create(
        lg.KIND_SESSION, "u-strict", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del del_handle
    directory = store.crew_log_dir(lg.KIND_SESSION, "u-strict")
    proved_header = store._proved_header
    holds_no_segment = store._holds_no_segment
    content_checks = []

    def unreadable_header(candidate):
        if candidate == directory:
            return None
        return proved_header(candidate)

    def emptied_on_recheck(candidate):
        if candidate == directory:
            content_checks.append(candidate)
            _leave_residue("u-strict", ())
        return holds_no_segment(candidate)

    monkeypatch.setattr(store, "unprovable_session_units", lambda: 0)
    monkeypatch.setattr(store, "_proved_header", unreadable_header)
    monkeypatch.setattr(store, "_holds_no_segment", emptied_on_recheck)

    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)

    assert content_checks
    _refused_as_changing(raised)


@pytest.mark.asyncio
async def test_a_unit_retention_takes_a_segment_from_as_each_check_reads_it_reads_as_changing(
    monkeypatch,
):
    """Retention removes a unit's segments one at a time, header segment first, so a unit
    whose header will not prove can lose a segment between the reads that decide it, with
    a later segment still holding entries. Both the pre-check and the strict listing see
    that the unit's segments changed under them and ask for another rebuild, instead of
    calling it a unit to repair or a listing that is incomplete."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    await _rolled_board(monkeypatch)
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-leaving", owner="raymond", agent="kirocrew", slot=WORKER
    )
    for turn in range(1, 5):
        _turn(handle, turn)
    del handle
    directory = store.crew_log_dir(lg.KIND_SESSION, "u-leaving")
    assert len(lg.segment_paths(lg.KIND_SESSION, "u-leaving")) >= 4
    proved_header = store._proved_header
    holds_no_segment = store._holds_no_segment
    taken = []

    def unreadable_header(candidate):
        if candidate == directory:
            return None
        return proved_header(candidate)

    def retention_takes_the_next_segment(candidate):
        if candidate == directory:
            segments = lg.segment_paths(lg.KIND_SESSION, "u-leaving")
            if len(segments) > 1:
                segments[0].unlink()
                taken.append(segments[0].name)
        return holds_no_segment(candidate)

    monkeypatch.setattr(store, "_proved_header", unreadable_header)
    monkeypatch.setattr(store, "_holds_no_segment", retention_takes_the_next_segment)

    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)

    _refused_as_changing(raised)
    assert len(taken) >= 3, taken


def test_a_unit_removed_and_made_again_under_the_listing_reads_as_the_store_changing():
    """A unit retention removed and a writer made again under the same id between two
    reads of one held listing has the same segment names and different files. The read
    of the new unit is told the store changed, not folded as if it were the listed one."""
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.atomic_write import rename_with_retry
    from kiro_crew.crew_log import CrewLog, store

    def made() -> None:
        del_handle = CrewLog.create(
            lg.KIND_SESSION, "u-again", owner="raymond", agent="kirocrew", slot=WORKER
        )
        del del_handle

    made()
    directory = store.crew_log_dir(lg.KIND_SESSION, "u-again")
    original = directory.with_name(f"{directory.name}-original")
    with eager.paused(), store.held_listing():
        assert projection.open_session_log("u-again") is not None
        rename_with_retry(directory, original)
        made()
        handle = projection.open_session_log("u-again")
        with pytest.raises(store.ListedUnitUnreadable):
            list(handle.iter_from(1))
    with eager.paused():
        shutil.rmtree(original)


def test_a_listed_unit_with_only_numbered_segments_that_turns_unreadable_is_refused():
    """A listed unit that cannot be scanned is unreadable, not empty."""
    import os

    from kiro_crew import crew_log as lg
    from kiro_crew.atomic_write import rename_with_retry
    from kiro_crew.crew_log import CrewLog, store

    if sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("directory mode bits do not deny this process")
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-numbered-only", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    directory = store.crew_log_dir(lg.KIND_SESSION, "u-numbered-only")
    with eager.paused():
        rename_with_retry(directory / "log.jsonl", directory / "log.2.jsonl")

    with store.held_listing():
        directory.chmod(0o300)
        try:
            with pytest.raises(PermissionError):
                projection.open_session_log("u-numbered-only")
        finally:
            directory.chmod(0o700)


def test_a_plain_held_listing_reads_no_unit_folder_as_it_is_taken(monkeypatch):
    """Recording a named slot costs one folder read per unit in that slot, so plain
    holders enter without one."""
    import os

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    for unit in ("u-plain-1", "u-plain-2"):
        del_handle = CrewLog.create(
            lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=WORKER
        )
        del del_handle
    scanned = []
    real_scandir = os.scandir

    def counting_scandir(path=".", *args, **kwargs):
        scanned.append(str(path))
        return real_scandir(path, *args, **kwargs)

    with store.held_listing():
        pass
    monkeypatch.setattr(os, "scandir", counting_scandir)
    with store.held_listing() as listing:
        assert sorted(listing[WORKER]) == ["u-plain-1", "u-plain-2"]
    assert not [path for path in scanned if "u-plain" in path]
    with store.held_listing(record_units=(WORKER,)):
        pass
    scanned_units = {path for path in scanned if "u-plain" in path}
    expected_scans = {
        str(lg.crew_log_dir(lg.KIND_SESSION, unit)) for unit in ("u-plain-1", "u-plain-2")
    }
    assert scanned_units == expected_scans


@pytest.mark.asyncio
async def test_rebuild_retention_check_records_only_the_slots_it_folds(monkeypatch):
    """Unrelated retained units do not enlarge the rebuild's final retention check."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    _real_units(monkeypatch)
    item_id = await _board()
    unrelated = {f"u-unrelated-{index}" for index in range(4)}
    for index, unit_id in enumerate(sorted(unrelated)):
        handle = CrewLog.create(
            lg.KIND_SESSION,
            unit_id,
            owner="raymond",
            agent="kirocrew",
            slot=f"unrelated-slot-{index}",
        )
        del handle
    refuse_lost = store.refuse_lost_listed_units
    checked = []

    def refuse_only_folded_slots():
        held = store._HELD_LISTING.get()
        assert held is not None
        checked.append(frozenset(held.segments))
        assert unrelated.isdisjoint(held.segments)
        return refuse_lost()

    monkeypatch.setattr(store, "refuse_lost_listed_units", refuse_only_folded_slots)
    wl.item_path(CONDUCTOR, item_id).unlink()

    counts = wl.rebuild_from_projection(CONDUCTOR)

    assert checked
    assert counts["items"] == 1, counts
    assert wl.read_work_item(CONDUCTOR, item_id) is not None


@pytest.mark.asyncio
async def test_a_unit_folder_that_will_not_stat_is_not_reported_as_changing(monkeypatch):
    """A permission fault that hides a unit's stat stays an unreadable-store error."""
    import os

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, eager, store

    await _rolled_board(monkeypatch)
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-stat-denied", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    directory = lg.crew_log_dir(lg.KIND_SESSION, "u-stat-denied")
    real_lstat = os.lstat
    real_proved = store._proved_header

    def denied_lstat(path, *args, **kwargs):
        if str(path) == str(directory):
            raise PermissionError(13, "Permission denied", str(path))
        return real_lstat(path, *args, **kwargs)

    def unreadable_header(path):
        if path == directory:
            return None
        return real_proved(path)

    monkeypatch.setattr(store, "_proved_header", unreadable_header)
    monkeypatch.setattr(os, "lstat", denied_lstat)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)

    assert "rebuild again" not in str(raised.value)
    assert "unreadable header" in str(raised.value)


@pytest.mark.asyncio
async def test_a_kept_segment_that_will_not_stat_at_the_last_check_is_not_passed_as_unchanged(
    monkeypatch,
):
    """The check after the fold is the last word on a kept unit. A recorded segment that
    will not stat then cannot be shown unchanged, so the rebuild stops as unable to read
    the crew log and writes nothing, instead of acting on what it folded."""
    import os

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLogError, store

    _real_units(monkeypatch)
    item_id = await _board()
    segment = lg.crew_log_dir(lg.KIND_SESSION, "u-worker") / "log.jsonl"
    real_lstat, real_refuse = os.lstat, store.refuse_lost_listed_units

    def denied_lstat(path, *args, **kwargs):
        if str(path) == str(segment):
            raise PermissionError(13, "Permission denied", str(path))
        return real_lstat(path, *args, **kwargs)

    def refuse_with_the_segment_denied():
        monkeypatch.setattr(os, "lstat", denied_lstat)
        try:
            real_refuse()
        finally:
            monkeypatch.setattr(os, "lstat", real_lstat)

    monkeypatch.setattr(store, "refuse_lost_listed_units", refuse_with_the_segment_denied)
    wl.item_path(CONDUCTOR, item_id).unlink()

    with eager.paused(), pytest.raises(CrewLogError) as raised:
        wl.rebuild_from_projection(CONDUCTOR)

    assert "could not read the crew log" in str(raised.value), raised.value
    assert not wl.item_path(CONDUCTOR, item_id).exists()


def test_a_unit_folder_that_will_not_read_is_not_a_loss(monkeypatch):
    """A permission or I/O fault on a recorded unit's folder stays the same on the next
    rebuild, so it is not read as the unit leaving; the read reports it itself."""
    import os

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-denied", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    directory = lg.crew_log_dir(lg.KIND_SESSION, "u-denied")
    real_scandir = os.scandir

    def denied_scandir(path=".", *args, **kwargs):
        if str(path) == str(directory):
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path, *args, **kwargs)

    with store.held_listing(record_units=(WORKER,)):
        monkeypatch.setattr(os, "scandir", denied_scandir)
        assert store._listed_unit_lost(lg.KIND_SESSION, "u-denied") is False
        monkeypatch.setattr(os, "scandir", real_scandir)
        directory.joinpath(lg.segment_paths(lg.KIND_SESSION, "u-denied")[0].name).unlink()
        assert store._listed_unit_lost(lg.KIND_SESSION, "u-denied") is True


@pytest.mark.asyncio
async def test_a_unit_published_as_the_listing_reads_it_asks_for_a_rebuild(monkeypatch):
    """``create`` makes a unit's folder and publishes its header as a second step, so a
    listing can read the folder before the header and find it holding entries by the time
    it refuses. That unit proves now: the rebuild is told to run again, not refused as
    unreadable."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    await _rolled_board(monkeypatch)
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-late", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    late = lg.crew_log_dir(lg.KIND_SESSION, "u-late")
    real_proved = store._proved_header
    missed = []

    def header_not_yet_published(directory):
        # Only the listing's scan lands in the window; every later read sees the header.
        scanning = sys._getframe(1).f_code.co_name == "_list_slot_index"
        if directory == late and scanning and not missed:
            missed.append(directory)
            return None
        return real_proved(directory)

    monkeypatch.setattr(store, "_proved_header", header_not_yet_published)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    assert missed, "the listing never read the new unit"
    _refused_as_changing(raised)


@pytest.mark.parametrize(
    ("change", "read"),
    [("published", 1), ("removed", 1), ("removed", 2)],
    ids=["published-first-read", "removed-first-read", "removed-second-read"],
)
def test_a_unit_changing_as_the_pre_check_reads_it_is_not_unprovable(monkeypatch, change, read):
    """The rebuild's pre-check counts units no fold will see. A unit ``create`` publishes,
    or retention removes, while the check reads it is the store changing: it does not
    count, so the rebuild is never told to repair a store that was only moving."""
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    _real_units(monkeypatch)
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-moving", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    moving = lg.crew_log_dir(lg.KIND_SESSION, "u-moving")
    real_proved = store._proved_header
    met = []

    def changing_as_read(directory):
        if directory != moving or len(met) >= read:
            return real_proved(directory)
        met.append(directory)
        if len(met) < read:
            return None
        if change == "removed":
            with eager.paused():
                shutil.rmtree(directory)
        return None

    monkeypatch.setattr(store, "_proved_header", changing_as_read)
    assert store.unprovable_session_units() == 0
    assert len(met) == read, "the pre-check never reached the read under test"


@pytest.mark.asyncio
async def test_a_unit_removed_as_the_listing_refuses_it_asks_for_a_rebuild(monkeypatch):
    """Retention can remove a unit after the strict listing found it holding entries it
    could not prove and before the listing reads its header once more. The unit is gone,
    so the rebuild is told to run again, not refused as unreadable."""
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    await _rolled_board(monkeypatch)
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-leaving", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    leaving = lg.crew_log_dir(lg.KIND_SESSION, "u-leaving")
    real_proved = store._proved_header
    real_holding = store._unproven_holding_content
    scanned = []

    def scan_misses_it(directory):
        if directory == leaving and sys._getframe(1).f_code.co_name == "_list_slot_index":
            scanned.append(directory)
            return None
        return real_proved(directory)

    def holding_then_removed(root, unproven, **kwargs):
        blocked = real_holding(root, unproven, **kwargs)
        if blocked is not None and root / blocked == leaving:
            with eager.paused():
                shutil.rmtree(leaving)
        return blocked

    monkeypatch.setattr(store, "_proved_header", scan_misses_it)
    monkeypatch.setattr(store, "_unproven_holding_content", holding_then_removed)
    with eager.paused(), pytest.raises(Exception) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    assert scanned, "the listing never read the leaving unit"
    _refused_as_changing(raised)


def _rebuild_counting_folder_listings(monkeypatch, item_id: str, units) -> tuple[dict, dict]:
    """Rebuild the conductor's board and count, per unit in *units*, the listings of that
    unit's folder made while the rebuild holds its listing (and so the board's locks)."""
    import os
    from contextlib import contextmanager
    from pathlib import Path

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    folders = {str(lg.crew_log_dir(lg.KIND_SESSION, unit)): unit for unit in units}
    reads: dict[str, int] = {}
    holding = []
    real_scandir, real_listdir, real_held = os.scandir, os.listdir, store.held_listing
    real_glob = Path.glob

    def note(path) -> None:
        unit = folders.get(str(path))
        if unit and holding:
            reads[unit] = reads.get(unit, 0) + 1

    def counting_scandir(path=".", *args, **kwargs):
        note(path)
        return real_scandir(path, *args, **kwargs)

    def counting_listdir(path=".", *args, **kwargs):
        note(path)
        return real_listdir(path, *args, **kwargs)

    def counting_glob(self, *args, **kwargs):
        note(self)
        return real_glob(self, *args, **kwargs)

    @contextmanager
    def counted_listing(*args, **kwargs):
        holding.append(True)
        try:
            with real_held(*args, **kwargs) as listing:
                yield listing
        finally:
            holding.clear()

    monkeypatch.setattr(store, "held_listing", counted_listing)
    monkeypatch.setattr(os, "scandir", counting_scandir)
    monkeypatch.setattr(os, "listdir", counting_listdir)
    monkeypatch.setattr(Path, "glob", counting_glob)
    wl.item_path(CONDUCTOR, item_id).unlink()
    with eager.paused():
        counts = wl.rebuild_from_projection(CONDUCTOR)
    return counts, reads


@pytest.mark.asyncio
async def test_a_rebuild_lists_each_kept_unit_folder_once_under_the_locks(monkeypatch):
    """The rebuild records every unit the folded slots kept with one read of its folder.
    The retention checks stat what that read recorded, and the fold's discovery, opens,
    walks, header and opening reads take the unit's segments from it, so each kept unit's
    folder is listed once while the board's locks are held, however many units are kept."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    _real_units(monkeypatch)
    item_id = await _board()
    for index in range(4):
        handle = CrewLog.create(
            lg.KIND_SESSION, f"u-kept-{index}", owner="raymond", agent="kirocrew", slot=WORKER
        )
        del handle
    kept = (*store.session_units_for_slot(CONDUCTOR), *store.session_units_for_slot(WORKER))
    assert len(kept) == 6

    counts, reads = _rebuild_counting_folder_listings(monkeypatch, item_id, kept)

    assert counts["items"] == 1, counts
    assert reads == {unit: 1 for unit in kept}, reads


@pytest.mark.asyncio
async def test_a_rebuild_of_a_board_no_worker_reports_to_lists_its_own_units_once(monkeypatch):
    """A board no worker slot reports to is folded from its own units alone (the warm
    fold, which checks each unit's log identity and savepoint). Those checks take the
    unit's segments from the record too, so its folders are listed once under the locks."""
    from kiro_crew.crew_log import store

    _real_units(monkeypatch)
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    own = store.session_units_for_slot(CONDUCTOR)

    counts, reads = _rebuild_counting_folder_listings(monkeypatch, body["item"]["item_id"], own)

    assert counts["items"] == 1, counts
    assert reads == {unit: 1 for unit in own}, reads


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="a symlink needs a privilege on Windows")
async def test_a_kept_unit_whose_segment_is_a_link_is_folded_not_retried(monkeypatch, tmp_path):
    """The retention check compares each recorded segment as it was listed, a link as the
    link, so a segment that is a link to its file reads as unchanged and the rebuild folds
    the unit instead of asking for a rebuild every time."""
    import os

    from kiro_crew import crew_log as lg
    from kiro_crew.atomic_write import replace_with_retry

    _real_units(monkeypatch)
    item_id = await _board()
    segment = lg.crew_log_dir(lg.KIND_SESSION, "u-worker") / "log.jsonl"
    target = tmp_path / "log.jsonl"
    replace_with_retry(segment, target)
    os.symlink(target, segment)
    wl.item_path(CONDUCTOR, item_id).unlink()

    with eager.paused():
        try:
            counts = wl.rebuild_from_projection(CONDUCTOR)
        except wl.WorkLedgerError as exc:
            pytest.fail(f"the rebuild refused a unit whose segment is a link: {exc}")

    assert counts["items"] == 1, counts


@pytest.mark.asyncio
async def test_savepoints_a_rebuild_writes_part_way_through_its_fold_list_no_unit_again(
    monkeypatch,
):
    """A cold fold writes a savepoint every few entries, and each write first checks that
    its unit still has a segment. That check takes the segments from the record, so the
    savepoints a long fold writes under the locks list no unit folder again."""
    from kiro_crew.crew_log import projection_slot_memo, store

    _real_units(monkeypatch)
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    own = store.session_units_for_slot(CONDUCTOR)
    monkeypatch.setattr(projection_slot_memo, "SAVE_DURING_FOLD_ENTRIES", 1)
    saves = []
    real_save = projection_slot_memo._save_during_fold

    def counting_save_during_fold(*args, **kwargs):
        save = real_save(*args, **kwargs)

        def counted(*inner, **inner_kwargs):
            saves.append(inner[0])
            return save(*inner, **inner_kwargs)

        return counted

    monkeypatch.setattr(projection_slot_memo, "_save_during_fold", counting_save_during_fold)

    counts, reads = _rebuild_counting_folder_listings(monkeypatch, body["item"]["item_id"], own)

    assert counts["items"] == 1, counts
    assert saves, "the rebuild's fold wrote no savepoint part way through"
    assert reads == {unit: 1 for unit in own}, reads


@pytest.mark.asyncio
async def test_a_rebuild_lists_a_kept_unit_with_no_cut_counter_once_under_the_locks(monkeypatch):
    """A unit written before cut counters existed has no counter, so the fold carries and
    then confirms a digest of its raw records instead. That digest walks the segments the
    record holds, so such a unit's folder is listed once under the locks like any other."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    _real_units(monkeypatch)
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    own = store.session_units_for_slot(CONDUCTOR)
    for unit in own:
        (lg.crew_log_dir(lg.KIND_SESSION, unit) / ".cuts").unlink(missing_ok=True)
        assert off_loop(lambda unit=unit: projection.open_session_log(unit).cuts()) is None

    counts, reads = _rebuild_counting_folder_listings(monkeypatch, body["item"]["item_id"], own)

    assert counts["items"] == 1, counts
    assert reads == {unit: 1 for unit in own}, reads


def test_a_savepoint_written_under_the_record_after_its_unit_was_removed_is_discarded(
    monkeypatch,
):
    """A savepoint written part way through a rebuild's fold checks that its unit still
    has a segment, and removes what it wrote when none is left. Under the held listing
    that check stats the segments the record holds, so a unit a writer removed since the
    record reads as gone and its savepoint files are not left on disk."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, checkpoint, store

    _real_units(monkeypatch)
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-removed", owner="raymond", agent="kirocrew", slot=WORKER
    )
    _turn(handle, 1)
    directory = lg.crew_log_dir(lg.KIND_SESSION, "u-removed")

    with store.held_listing(record_units=(WORKER,)):
        assert store.recorded_segment_paths(lg.KIND_SESSION, "u-removed")
        for segment in lg.segment_paths(lg.KIND_SESSION, "u-removed"):
            segment.unlink()
        written = directory / "savepoint.json"
        written.write_text("{}")
        discarded = checkpoint._discard_if_unit_gone(handle, directory)

    assert discarded
    assert not written.exists()


def test_a_mark_read_from_the_record_is_not_cached_against_a_segment_rolled_since(monkeypatch):
    """Under a held listing a recorded unit's mark is read from the segments the record
    holds, and a segment rolled after the record is not among them. The live folder's
    stamps do not describe that mark, so it is not cached, and no stale mark outlives the
    listing to stand for the unit in later warm reads."""
    from collections import OrderedDict
    from typing import NamedTuple

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog
    from kiro_crew.crew_log import projection_unit_mark_cache as unit_marks
    from kiro_crew.crew_log import store

    class Mark(NamedTuple):
        origin: str
        mtime_ns: int

    _real_units(monkeypatch)
    CrewLog.create(lg.KIND_SESSION, "u-marked", owner="raymond", agent="kirocrew", slot=WORKER)
    _turn(projection.open_session_log("u-marked"), 1)
    monkeypatch.setattr(unit_marks, "_mark_cache", OrderedDict())
    monkeypatch.setattr(unit_marks, "_MARK_RACY_NS", 0)
    snapshot = Mark("origin", 1)

    with store.held_listing(record_units=(WORKER,)):
        assert store.recorded_segment_paths(lg.KIND_SESSION, "u-marked") is not None
        (lg.crew_log_dir(lg.KIND_SESSION, "u-marked") / "log.2.jsonl").write_bytes(b"")
        mark = unit_marks._read_and_cache_mark("home", "u-marked", lambda unit: snapshot)

    assert mark == snapshot
    assert unit_marks._held_mark("home", "u-marked") is None
