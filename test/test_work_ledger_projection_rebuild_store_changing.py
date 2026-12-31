"""The work ledger rebuild while retention changes the crew log under it.

Under a held listing, a listed unit whose segment, lock or directory goes while the
rebuild reads it is the store changing, so the rebuild answers "rebuild again". A
broken layout that every rebuild meets the same way keeps its own error, so the rebuild
never asks for a retry that cannot succeed. Outside a held listing nothing relies on the
unit being listed, so every error stays as it is.
"""

from __future__ import annotations

import errno

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import ACCEPTANCE, CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import projection

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated = work_ledger_projection_helpers._isolated


def test_a_listed_units_segment_gone_as_its_tail_is_read_reads_as_the_store_changing(
    monkeypatch,
):
    """Retention can unlink the segment an open listed before the open reads its tail.
    Under a held listing that names the unit, that missing segment is the store changing,
    so the rebuild is told to run again rather than that the store is unreadable."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-tail-gone", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    scan_tail = store._scan_tail

    def unlink_then_scan(path):
        for segment in store.segment_paths(lg.KIND_SESSION, "u-tail-gone"):
            segment.unlink()
        return scan_tail(path)

    monkeypatch.setattr(store, "_scan_tail", unlink_then_scan)
    with store.held_listing(), pytest.raises(Exception) as raised:
        projection.open_session_log("u-tail-gone")
    assert isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)


def test_a_segment_gone_as_its_tail_is_read_outside_a_held_listing_keeps_its_own_error(
    monkeypatch,
):
    """Outside a held listing nothing relies on the unit being listed, so a segment that
    goes while an open reads its tail keeps its own file-not-found error."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-tail-gone-free", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    scan_tail = store._scan_tail

    def unlink_then_scan(path):
        for segment in store.segment_paths(lg.KIND_SESSION, "u-tail-gone-free"):
            segment.unlink()
        return scan_tail(path)

    monkeypatch.setattr(store, "_scan_tail", unlink_then_scan)
    with pytest.raises(FileNotFoundError) as raised:
        CrewLog.open(lg.KIND_SESSION, "u-tail-gone-free")
    assert not isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)


def test_a_listed_unit_removed_as_its_lock_opens_reads_as_the_store_changing(monkeypatch):
    """Retention can remove a listed unit's directory between the open making it and
    creating its lock file. Under a held listing that names the unit, that missing lock
    is the store changing, because the segment the open listed is gone as well."""
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-lock-gone", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    unit_dir = store.crew_log_dir(lg.KIND_SESSION, "u-lock-gone")
    make_private = store._mkdir_private

    def make_then_remove(directory, *args, **kwargs):
        made = make_private(directory, *args, **kwargs)
        if directory == unit_dir:
            shutil.rmtree(unit_dir)
        return made

    monkeypatch.setattr(store, "_mkdir_private", make_then_remove)
    with store.held_listing(), pytest.raises(Exception) as raised:
        projection.open_session_log("u-lock-gone")
    assert isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)


def test_a_listed_units_segments_and_lock_gone_as_its_lock_opens_read_as_the_store_changing(
    monkeypatch,
):
    """Retention unlinks a unit's segments and then its lock while the directory still
    stands. Under a held listing that names the unit, a lock that will not open once no
    segment is left is the store changing, so the rebuild is told to run again."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-emptying", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    unit_dir = store.crew_log_dir(lg.KIND_SESSION, "u-emptying")
    lock = store._lock_path(lg.KIND_SESSION, "u-emptying")
    make_private = store._mkdir_private

    def make_then_empty(directory, *args, **kwargs):
        made = make_private(directory, *args, **kwargs)
        if directory == unit_dir:
            for segment in store.segment_paths(lg.KIND_SESSION, "u-emptying"):
                segment.unlink()
            lock.unlink(missing_ok=True)
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(lock))
        return made

    monkeypatch.setattr(store, "_mkdir_private", make_then_empty)
    with store.held_listing(), pytest.raises(Exception) as raised:
        projection.open_session_log("u-emptying")
    assert unit_dir.is_dir()
    assert isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)


def test_a_lock_link_to_a_missing_directory_answers_as_unreadable_crew_log_data(
    monkeypatch, tmp_path
):
    """A unit whose lock is a link into a directory that does not exist fails every open
    the same way while its segments stay, so the rebuild answers as unreadable crew-log
    data and never tells the operator to rebuild again for a store that will not read."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, emit, store
    from kiro_crew.crew_log.errors import CrewLogError

    wl.ensure_conductor(CONDUCTOR, goal="ship it")
    item_id = wl.apply_conductor_action(
        CONDUCTOR, "create", title="item one", acceptance=ACCEPTANCE
    )["item"].item_id
    monkeypatch.setattr(emit, "enabled", lambda: True)
    for unit, slot in (("u-board-lock", CONDUCTOR), ("u-worker-lock", WORKER)):
        handle = CrewLog.create(lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=slot)
        del handle
    mine = {"slot": CONDUCTOR, "actor": "conductor", "by": CONDUCTOR}
    assert emit.on_work_recorded(
        "u-board-lock", {**mine, "action": "goal", "goal": "ship it", "round": 1, "depth": 0}
    )
    assert emit.on_work_recorded(
        "u-board-lock",
        {
            **mine,
            "action": "create",
            "item_id": item_id,
            "title": "item one",
            "acceptance": ACCEPTANCE,
        },
    )
    assert emit.on_work_recorded(
        "u-worker-lock",
        {
            "slot": CONDUCTOR,
            "actor": "worker",
            "by": WORKER,
            "action": "report",
            "item_id": item_id,
            "status": "blocked",
            "summary": "only in the worker's log",
        },
    )
    lock = store._lock_path(lg.KIND_SESSION, "u-worker-lock")
    lock.unlink(missing_ok=True)
    lock.symlink_to(tmp_path / "missing" / "lock")
    for _attempt in range(2):
        with pytest.raises((wl.WorkLedgerError, CrewLogError)) as raised:
            wl.rebuild_from_projection(CONDUCTOR)
        assert getattr(raised.value, "code", None) != wl.CODE_CREW_LOG_INCOMPLETE, raised.value
        assert isinstance(raised.value, CrewLogError), repr(raised.value)


def test_a_crew_log_root_that_is_a_file_answers_as_unreadable_crew_log_data():
    """A crew-log root that is a regular file is a broken layout, not the store changing:
    every rebuild meets it again. It answers as unreadable crew-log data, so the operator
    is never told to rebuild again for a store that will not read."""
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CrewLogError

    wl.ensure_conductor(CONDUCTOR, goal="ship it")
    handle = CrewLog.create(
        lg.KIND_SESSION, "u-root-file", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    root = store.crew_log_dir(lg.KIND_SESSION, "u-root-file").parent
    shutil.rmtree(root)
    root.write_text("not a directory\n")
    for _attempt in range(2):
        with pytest.raises(CrewLogError) as raised:
            wl.rebuild_from_projection(CONDUCTOR)
        assert not isinstance(raised.value, store.ListedUnitUnreadable)


def test_a_listed_units_log_emptied_between_its_check_and_its_open_reads_as_the_store_changing(
    monkeypatch,
):
    """Retention can empty a unit between the fold's check that its log exists and the
    open. Under a held listing that names it, the open's "no crew log" is the store
    changing, so the rebuild is told to run again, not that the store is unreadable."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CrewLogError

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-emptied", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle

    def check_then_empty(_cls, kind, unit_id):
        for segment in store.segment_paths(kind, unit_id):
            segment.unlink()
        return True

    monkeypatch.setattr(CrewLog, "exists", classmethod(check_then_empty))
    with store.held_listing():
        with pytest.raises(CrewLogError) as raised:
            projection.open_session_log("u-emptied")
    assert isinstance(raised.value, store.ListedUnitUnreadable), raised.value


def test_a_listed_units_log_that_opens_as_missing_with_its_segments_in_place_keeps_its_error(
    monkeypatch,
):
    """A log whose only segment the open skips (a rolled segment still awaiting removal)
    opens as missing on every rebuild while its segments stay, so under a held listing it
    keeps its own "no crew log" error and never asks for a retry that cannot succeed."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CODE_NO_LEDGER, CrewLogError

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-rolled", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    monkeypatch.setattr(store, "_rollback_pending", lambda _path: True)
    for _attempt in range(2):
        with store.held_listing(), pytest.raises(CrewLogError) as raised:
            projection.open_session_log("u-rolled")
        assert not isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)
        assert raised.value.code == CODE_NO_LEDGER, raised.value


def test_a_listed_units_header_segment_gone_as_it_opens_reads_as_the_store_changing(
    monkeypatch,
):
    """Retention can unlink the segment the open took its header from after the open
    listed it. Under a held listing that names the unit, the open's "no readable header"
    is the store changing, so the rebuild is told to run again."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CrewLogError

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-unlinked", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    settle = CrewLog._settle_tail

    def settle_then_unlink(kind, unit_id):
        settled = settle(kind, unit_id)
        for segment in store.segment_paths(kind, unit_id):
            segment.unlink()
        return settled

    monkeypatch.setattr(
        CrewLog, "_settle_tail", classmethod(lambda _cls, *a: settle_then_unlink(*a))
    )
    with store.held_listing(), pytest.raises(CrewLogError) as raised:
        projection.open_session_log("u-unlinked")
    assert isinstance(raised.value, store.ListedUnitUnreadable), raised.value


def test_a_listed_units_damaged_header_keeps_its_own_failure():
    """A header that does not parse while every segment stays is the log's own damage.
    Under a held listing it keeps its bad-header error rather than reading as the store
    changing, so the rebuild never asks for a retry that cannot succeed."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CODE_BAD_HEADER, CrewLogError

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-damaged", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    (segment,) = store.segment_paths(lg.KIND_SESSION, "u-damaged")
    with store.held_listing():
        assert store.listing_held("u-damaged")
        segment.write_bytes(b"{not a header\n")
        with pytest.raises(CrewLogError) as raised:
            projection.open_session_log("u-damaged")
    assert not isinstance(raised.value, store.ListedUnitUnreadable)
    assert raised.value.code == CODE_BAD_HEADER


def test_a_missing_file_beside_a_listed_units_segment_keeps_its_own_error(monkeypatch):
    """Under a held listing, a file-not-found error while the segment being read is still
    there is not the store changing, so it keeps its own error."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-beside", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle

    def scan_tail_missing_a_neighbour(path):
        raise FileNotFoundError(2, "No such file or directory", str(path.parent / "neighbour"))

    monkeypatch.setattr(store, "_scan_tail", scan_tail_missing_a_neighbour)
    with store.held_listing(), pytest.raises(FileNotFoundError) as raised:
        assert store.listing_held("u-beside")
        CrewLog.open(lg.KIND_SESSION, "u-beside")
    assert not isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)


def test_a_damaged_header_outside_a_held_listing_keeps_its_own_failure():
    """Outside a held listing a header that does not parse keeps its bad-header error, so a
    reader that is not rebuilding is never told to retry."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CODE_BAD_HEADER, CrewLogError

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-damaged-free", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    (segment,) = store.segment_paths(lg.KIND_SESSION, "u-damaged-free")
    segment.write_bytes(b"{not a header\n")
    with pytest.raises(CrewLogError) as raised:
        projection.open_session_log("u-damaged-free")
    assert not isinstance(raised.value, store.ListedUnitUnreadable)
    assert raised.value.code == CODE_BAD_HEADER


def test_a_listed_units_segments_and_lock_gone_as_a_read_locks_read_as_the_store_changing(
    monkeypatch,
):
    """Retention can unlink an open unit's segments and lock while a read takes the lock
    to snapshot its segments. Under a held listing that names the unit, that read is the
    store changing, so the rebuild is told to run again."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-read-gone", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    unit_dir = store.crew_log_dir(lg.KIND_SESSION, "u-read-gone")
    lock = store._lock_path(lg.KIND_SESSION, "u-read-gone")
    with store.held_listing():
        reader = CrewLog.open(lg.KIND_SESSION, "u-read-gone")
        make_private = store._mkdir_private

        def make_then_empty(directory, *args, **kwargs):
            made = make_private(directory, *args, **kwargs)
            if directory == unit_dir:
                for segment in store.segment_paths(lg.KIND_SESSION, "u-read-gone"):
                    segment.unlink()
                lock.unlink(missing_ok=True)
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(lock))
            return made

        monkeypatch.setattr(store, "_mkdir_private", make_then_empty)
        with pytest.raises(Exception) as raised:
            list(reader.iter_from(1))
    assert isinstance(raised.value, store.ListedUnitUnreadable), repr(raised.value)


def test_a_lock_link_to_a_missing_directory_beside_a_segment_fails_a_read(tmp_path):
    """A read that cannot take an open unit's lock while its segment is still there keeps
    the file-not-found error, so a broken lock never reads as an empty log."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-read-link", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    reader = CrewLog.open(lg.KIND_SESSION, "u-read-link")
    lock = store._lock_path(lg.KIND_SESSION, "u-read-link")
    lock.unlink(missing_ok=True)
    lock.symlink_to(tmp_path / "missing" / "lock")
    with pytest.raises(FileNotFoundError):
        list(reader.iter_from(1))


def test_a_units_segments_and_lock_gone_as_a_read_locks_outside_a_held_listing_keeps_its_error(
    monkeypatch,
):
    """Outside a held listing nothing relies on the unit being listed, so a read whose
    lock goes with the unit's last segment keeps the file-not-found error."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-read-unheld", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    unit_dir = store.crew_log_dir(lg.KIND_SESSION, "u-read-unheld")
    lock = store._lock_path(lg.KIND_SESSION, "u-read-unheld")
    reader = CrewLog.open(lg.KIND_SESSION, "u-read-unheld")
    make_private = store._mkdir_private

    def make_then_empty(directory, *args, **kwargs):
        made = make_private(directory, *args, **kwargs)
        if directory == unit_dir:
            for segment in store.segment_paths(lg.KIND_SESSION, "u-read-unheld"):
                segment.unlink()
            lock.unlink(missing_ok=True)
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(lock))
        return made

    monkeypatch.setattr(store, "_mkdir_private", make_then_empty)
    with pytest.raises(FileNotFoundError):
        list(reader.iter_from(1))


def test_a_units_lock_gone_as_it_opens_outside_a_held_listing_keeps_the_lock_error(monkeypatch):
    """Outside a held listing an open whose lock will not open re-raises that error as it
    is, so no check of what else is in the unit can replace it with an error of its own."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-open-unheld", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    unit_dir = store.crew_log_dir(lg.KIND_SESSION, "u-open-unheld")
    lock = store._lock_path(lg.KIND_SESSION, "u-open-unheld")
    make_private = store._mkdir_private

    def unlistable(*_args, **_kwargs):
        raise PermissionError(errno.EACCES, "Permission denied", str(unit_dir))

    def make_then_fail(directory, *args, **kwargs):
        made = make_private(directory, *args, **kwargs)
        if directory == unit_dir:
            monkeypatch.setattr(store, "segment_paths", unlistable)
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(lock))
        return made

    monkeypatch.setattr(store, "_mkdir_private", make_then_fail)
    with pytest.raises(FileNotFoundError):
        CrewLog.open(lg.KIND_SESSION, "u-open-unheld")
