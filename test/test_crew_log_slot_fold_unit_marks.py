"""A warm slot read settles each quiet unit with two stats, and still sees every change.

``_unit_marks`` keeps a unit's mark beside the stats of its directory and segments, and
reuses it while those stats hold: an older unit once its files are past the racy window,
the newest unit once a full read finds it quiet. These tests let the units age past the
racy window first, so the cached path is the one under test, then change a cached unit
in each way the full mark would notice and require the warm read to equal a cold fold.
The cost tests pin both sides: an empty warm read of a quiet slot costs about two file
system calls per unit, the newest included, and a newest unit taking writes costs its
full mark and nothing more.
"""

from __future__ import annotations

import gc
import json
import os
import shutil
import time
from typing import Any, Callable

import pytest
from crew_log_core_helpers import _split_into_segments
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew.config.paths import data_home
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_slot_memo as psm
from kiro_crew.crew_log import projection_unit_mark_cache as mark_cache
from kiro_crew.crew_log import store_handle, store_retention, store_units
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import wait_until

SLOT = "chat-unitmarks"
FIRST = "acp-older"
SECOND = "acp-newest"
#: The racy window under test: short, so a test waits a fraction of a second for it.
RACY_NS = 50_000_000
#: A racy window no test outlasts, so a unit written during the test stays "being written".
WRITING_NS = 3_600_000_000_000


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    _floor_monkeypatch.setattr(mark_cache, "_MARK_RACY_NS", RACY_NS)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()


def _unit(unit_id: str) -> None:
    CrewLog.create(lg.KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=SLOT)


def _ledger(unit_id: str, **fields: Any) -> None:
    payload: dict[str, Any] = {"slot": SLOT}
    payload.update(fields)
    crew_log_emit.on_ledger_recorded(unit_id, payload)
    assert_drained()


def _value(checkpoint: Any) -> str:
    return json.dumps(
        crew_log.projection_of(checkpoint).value, sort_keys=True, separators=(",", ":"), default=str
    )


def _warm(units: tuple[str, ...]) -> str:
    return _value(crew_log.fold_slot_warm("ledger", units, slot=SLOT))


def _cold(units: tuple[str, ...]) -> str:
    value = crew_log.fold_slot("ledger", units, slot=SLOT).value
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _cached(unit_id: str) -> bool:
    return (str(data_home()), unit_id) in mark_cache._mark_cache


def _unit_dir(unit_id: str):
    return lg.crew_log_dir(lg.KIND_SESSION, unit_id)


def _read_until_cached(units: tuple[str, ...], unit_id: str, *, slot: str = SLOT) -> None:
    """Warm-read *units* until *unit_id*'s files are past the racy window and cached."""

    def cached() -> bool:
        crew_log.fold_slot_warm("ledger", units, slot=slot)
        return _cached(unit_id)

    wait_until(cached, interval=0.02, describe=lambda: f"{unit_id} was never cached")


def _two_units() -> tuple[str, ...]:
    _unit(FIRST)
    _unit(SECOND)
    for step in range(4):
        _ledger(FIRST, goal="original goal", event=f"a{step}", event_kind="progress")
    _ledger(SECOND, goal="original goal", event="b", event_kind="progress")
    units = (FIRST, SECOND)
    assert _warm(units) == _cold(units)
    return units


def _warm_with_older_cached() -> tuple[str, ...]:
    """Two units, warm, FIRST's mark cached and SECOND freshly written, so not cached."""
    units = _two_units()
    _read_until_cached(units, FIRST)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mark_cache, "_MARK_RACY_NS", WRITING_NS)
        _ledger(SECOND, event="b while the older unit is cached", event_kind="progress")
        assert _warm(units) == _cold(units)
    assert _cached(FIRST)
    assert not _cached(SECOND), "a newest unit written within the racy window was cached"
    return units


def _warm_with_newest_cached() -> tuple[str, ...]:
    """Two units, warm, aged past the racy window, and both marks cached."""
    units = _two_units()
    _read_until_cached(units, SECOND)
    assert _warm(units) == _cold(units)
    assert _cached(FIRST) and _cached(SECOND)
    return units


def _grow(unit_id: str) -> None:
    _ledger(unit_id, event="late from the cached unit", event_kind="progress")


def _rewrite_same_size(unit_id: str) -> None:
    # Same length, so only the timestamps move: the weakest change a stat can see.
    for path in lg.segment_paths(lg.KIND_SESSION, unit_id):
        text = path.read_text()
        if "original goal" in text:
            path.write_text(text.replace("original goal", "REWRITTEN GO"))
            return
    raise AssertionError("nothing to rewrite")


def _recreate_on_the_same_inode(unit_id: str) -> None:
    """Remove *unit_id* and create it again, with the new bytes on the OLD inode."""
    head = lg.crew_log_path(lg.KIND_SESSION, unit_id)
    keep = head.parent / "keep.tmp"
    os.link(head, keep)
    old_inode = os.stat(head).st_ino
    for path in lg.segment_paths(lg.KIND_SESSION, unit_id):
        path.unlink()
    crew_log_emit.reset_caches()
    _unit(unit_id)
    _ledger(unit_id, goal="after the recreate", event="fresh", event_kind="progress")
    fresh = head.read_bytes()
    with open(keep, "r+b") as handle:
        handle.truncate(0)
        handle.write(fresh)
    os.replace(keep, head)
    assert os.stat(head).st_ino == old_inode
    crew_log_emit.reset_caches()


def _roll_a_new_segment(unit_id: str) -> None:
    _ledger(unit_id, event="into the next segment", event_kind="progress")
    _split_into_segments(lg.KIND_SESSION, unit_id, 4)


def _trim_leading_segments(unit_id: str) -> None:
    lg.crew_log_path(lg.KIND_SESSION, unit_id).unlink()


def _delete_the_unit(unit_id: str) -> None:
    for path in lg.segment_paths(lg.KIND_SESSION, unit_id):
        path.unlink()


_CHANGES = pytest.mark.parametrize(
    "change",
    [
        _grow,
        _rewrite_same_size,
        _recreate_on_the_same_inode,
        _roll_a_new_segment,
        _trim_leading_segments,
        _delete_the_unit,
    ],
    ids=lambda change: change.__name__.strip("_"),
)


@_CHANGES
def test_a_cached_older_unit_that_changed_reads_as_a_cold_fold(change: Callable[..., None]):
    units = _warm_with_older_cached()
    change(FIRST)
    assert _warm(units) == _cold(units)


@_CHANGES
def test_a_cached_newest_unit_that_changed_reads_as_a_cold_fold(change: Callable[..., None]):
    units = _warm_with_newest_cached()
    change(SECOND)
    assert _warm(units) == _cold(units)


def test_a_new_entry_in_a_cached_older_units_directory_reads_its_full_mark(monkeypatch):
    """A segment appearing with the old one untouched moves only the directory."""
    _unit(FIRST)
    _unit(SECOND)
    for step in range(4):
        _ledger(FIRST, event=f"a{step}", event_kind="progress")
    _ledger(SECOND, event="b", event_kind="progress")
    _split_into_segments(lg.KIND_SESSION, FIRST, 3)
    units = (FIRST, SECOND)
    assert _warm(units) == _cold(units)
    _read_until_cached(units, FIRST)
    before = [p.name for p in lg.segment_paths(lg.KIND_SESSION, FIRST)]

    # A stray file beside the segments: only the directory's stamp can see it.
    (_unit_dir(FIRST) / "neighbour.txt").write_text("x")
    calls: list[str] = []
    real = psm._unit_mark

    def counted(unit_id: str) -> Any:
        calls.append(unit_id)
        return real(unit_id)

    monkeypatch.setattr(psm, "_unit_mark", counted)
    _warm(units)
    assert FIRST in calls, "a new directory entry did not send the older unit to its full mark"
    assert [p.name for p in lg.segment_paths(lg.KIND_SESSION, FIRST)] == before


def test_a_cached_older_unit_swapped_for_a_link_is_never_read_through(tmp_path):
    units = _warm_with_older_cached()
    directory = _unit_dir(FIRST)
    outside = tmp_path / "outside"
    # Windows refuses to move a directory with a file held open, and the writers still
    # hold the unit's lease: drop them and collect, so their finalizers release it.
    crew_log_emit.reset_caches()
    gc.collect()
    shutil.move(str(directory), str(outside))
    for path in outside.iterdir():
        if path.name.startswith("log"):
            path.write_text(path.read_text().replace("original goal", "READ THROUGH"))
    make_dir_link(directory, outside)  # a junction on Windows, a symlink elsewhere

    marks = psm._unit_marks(units, str(data_home()))
    assert marks[0].origin is None
    try:
        value = _warm(units)
    except lg.CrewLogError:
        return
    assert "READ THROUGH" not in value


def _counting(monkeypatch) -> dict[str, int]:
    counts = {"calls": 0}

    def wrap(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def counted(*args: Any, **kwargs: Any) -> Any:
            counts["calls"] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    wrap(os, "stat")
    wrap(os, "lstat")
    wrap(os.path, "realpath")
    for module in (store_handle, store_units, store_retention):
        wrap(module, "_read_header_line")
    return counts


def _age_past_the_racy_window(units: tuple[str, ...]) -> None:
    """Wait until no directory or segment of *units* moved within the racy window."""

    def quiet() -> bool:
        newest = 0
        for unit_id in units:
            for path in (_unit_dir(unit_id), *lg.segment_paths(lg.KIND_SESSION, unit_id)):
                info = os.lstat(path)
                newest = max(newest, info.st_mtime_ns, info.st_ctime_ns)
        return newest < time.time_ns() - RACY_NS

    wait_until(quiet, interval=0.02, describe=lambda: f"{units} never went quiet")


def test_an_empty_warm_read_of_a_quiet_slot_costs_two_calls_per_unit_newest_included():
    units = tuple(f"acp-quiet-{n:02d}" for n in range(8))
    for unit_id in units:
        _unit(unit_id)
        _ledger(unit_id, event=unit_id, event_kind="progress")
    assert _warm(units) == _cold(units)
    _age_past_the_racy_window(units)
    # The first read after the slot went quiet stamps every unit; the next is the idle one.
    assert _warm(units) == _cold(units)

    with pytest.MonkeyPatch.context() as patch:
        counts = _counting(patch)
        crew_log.fold_slot_warm("ledger", units, slot=SLOT)
    assert counts["calls"] <= 2 * len(units) + 4, counts
    assert _warm(units) == _cold(units)


def test_a_newest_unit_taking_writes_costs_its_full_mark_and_nothing_more(monkeypatch):
    units = _warm_with_newest_cached()
    home = str(data_home())
    monkeypatch.setattr(mark_cache, "_MARK_RACY_NS", WRITING_NS)
    newest_dir = str(_unit_dir(SECOND))
    stamped: list[int] = []
    real_stamps = mark_cache._segment_stamps

    def stamps(directory: str, segments: Any) -> Any:
        if directory == newest_dir:
            stamped.append(len(stamped))
        return real_stamps(directory, segments)

    monkeypatch.setattr(mark_cache, "_segment_stamps", stamps)
    for step in range(3):
        _ledger(SECOND, event=f"live {step}", event_kind="progress")
        stamped.clear()
        with pytest.MonkeyPatch.context() as patch:
            counts = _counting(patch)
            psm._unit_mark(SECOND)
            alone = counts["calls"]
            counts["calls"] = 0
            psm._unit_marks(units, home)
            together = counts["calls"]
        # The first write after the unit was cached costs one failed stamp check, which
        # drops the entry; every later read is the full mark plus the older unit's two.
        allowed = alone + 2 + (2 if step == 0 else 0)
        assert together <= allowed, (step, alone, together)
        assert len(stamped) == (1 if step == 0 else 0), (step, stamped)
        assert not _cached(SECOND)
        assert _warm(units) == _cold(units)


def test_an_empty_warm_read_costs_at_most_two_calls_per_older_unit():
    sizes = (4, 16, 64)
    slots: dict[int, tuple[str, ...]] = {}
    for size in sizes:
        units = tuple(f"acp-flat-{size}-{n:03d}" for n in range(size))
        for unit_id in units:
            CrewLog.create(
                lg.KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=f"s{size}"
            )
            crew_log_emit.on_ledger_recorded(unit_id, {"slot": f"s{size}", "event": unit_id})
        assert_drained()
        slots[size] = units
    for size, units in slots.items():
        crew_log.fold_slot_warm("ledger", units, slot=f"s{size}")
    for size, units in slots.items():
        # Every unit's mark cached, the newest included, so each slot's read below
        # pays the same kind of cost for its newest unit.
        _age_past_the_racy_window(units)
        crew_log.fold_slot_warm("ledger", units, slot=f"s{size}")
        _read_until_cached(units, units[-2], slot=f"s{size}")
        assert all(_cached(unit_id) for unit_id in units[:-1])

    cost: dict[int, int] = {}
    with pytest.MonkeyPatch.context() as patch:
        counts = _counting(patch)
        for size, units in slots.items():
            counts["calls"] = 0
            crew_log.fold_slot_warm("ledger", units, slot=f"s{size}")
            cost[size] = counts["calls"]

    for size in sizes[1:]:
        assert cost[size] - cost[sizes[0]] <= 2 * (size - sizes[0]), cost
