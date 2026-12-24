"""A rolled session unit folds, and lists, exactly as the same unit in one file."""

from __future__ import annotations

import itertools
import os

from crew_log_projection_helpers import (  # noqa: F401 -- fixtures are used by name
    GATEWAY,
    _isolated_home,
    _log,
    _opened,
    _tool,
    _turn,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import checkpoint
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_session, read, store

_NAMES = (*crew_log.PROJECTION_NAMES, "outline")


def _write(unit_id, monkeypatch):
    clock = itertools.count(1_700_000_000_000)
    monkeypatch.setattr(store, "now_ms", lambda: next(clock))  # flake-ok: deterministic clock
    handle = _log(unit_id)
    _opened(handle)
    for turn in range(1, 9):
        _turn(handle, turn, credits=0.5 * turn)
        _tool(handle, turn, f"c{turn}", "shell")
        if turn == 3:
            prefix = crew_log.fold_session(unit_id, _NAMES)
    handle.append("session/closed", {"reason": "shutdown"}, src=GATEWAY)
    return prefix


def test_a_rolled_unit_folds_exactly_as_an_unrolled_one(monkeypatch):
    monkeypatch.setattr(checkpoint, "MIN_ADVANCE_ENTRIES", 1)
    flat_prefix = _write("s-flat", monkeypatch)
    flat = crew_log.fold_session("s-flat", _NAMES)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 2000)
    origins = []
    monkeypatch.setattr(projection_session, "_note_session_fold_origin", origins.append)
    prefix = _write("s-rolled", monkeypatch)
    assert len(lg.segment_paths(lg.KIND_SESSION, "s-rolled")) > 2
    resumed = crew_log.fold_session("s-rolled", _NAMES)
    warm = crew_log.fold_session("s-rolled", _NAMES, since=prefix)
    assert origins == ["cold", "savepoint", "warm"]
    for name in _NAMES:
        assert prefix.projection(name).value == flat_prefix.projection(name).value, name
        assert (
            resumed.projection(name).value
            == warm.projection(name).value
            == flat.projection(name).value
        ), name


def test_an_active_rolled_unit_is_listed_by_its_newest_segment(monkeypatch):
    handle = _log("s-rolled")
    _opened(handle)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1)
    _turn(handle, 1)
    directory = lg.crew_log_dir(lg.KIND_SESSION, "s-rolled")
    head, *rest = lg.segment_paths(lg.KIND_SESSION, "s-rolled")
    assert rest
    empty = directory / f"log.{handle.last_seq + 1}.jsonl"
    empty.touch()
    os.utime(empty, (3_000, 3_000))
    os.utime(head, (1_000, 1_000))
    os.utime(rest[-1], (2_000, 2_000))
    os.utime(directory, (1_500, 1_500))

    assert read._written_at(directory) == 2_000


def test_tree_edge_cache_follows_the_newest_nonempty_segment():
    from kiro_crew.crew_log.session_tree import SessionTree

    opened = {"agent": "kirocrew", "model": "opus", "cwd": "/w", "owner": "r", "resumed": False}
    child, parent = _log("s-a", slot="A"), _log("s-d", slot="D")
    child.append("session/opened", {**opened, "slot": "A"}, src=GATEWAY)
    parent.append("session/opened", {**opened, "slot": "D"}, src=GATEWAY)
    child.append("session/adopted", {"parent": {"slot": "D"}}, src=GATEWAY)
    child.path.with_name("log.3.jsonl").touch()
    scanner = SessionTree()
    assert scanner.reading(with_edges=True).nodes["A"].parent_slot == "D"
    child.append("session/released", {"previous_parent": {"slot": "D"}}, src=GATEWAY)
    assert scanner.reading(with_edges=True).nodes["A"].parent_slot is None


def test_a_rolled_units_page_reads_and_listing_row_skip_its_earlier_segments(monkeypatch):
    from kiro_crew.crew_log import store_handle

    monkeypatch.setattr(checkpoint, "MIN_ADVANCE_ENTRIES", 1)
    handle = _log("s-rolled")
    _opened(handle)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1)
    for turn in range(1, 25):
        _turn(handle, turn)
    assert len(lg.segment_paths(lg.KIND_SESSION, "s-rolled")) > 20
    read._listed_row("s-rolled", with_type_counts=False)  # leaves a savepoint

    decoded: list[str] = []
    framer = store_handle._iter_entries_located

    def spy(path, *args, **kwargs):
        for item in framer(path, *args, **kwargs):
            decoded.append(path.name)
            yield item

    monkeypatch.setattr(store_handle, "_iter_entries_located", spy)
    last = handle.last_seq
    reads = {
        "get": lambda: handle.get(last - 2),
        "page": lambda: handle.page(limit=3),
        "read_page": lambda: read.read_page("s-rolled", last - 2, last),
        "listing": lambda: read._listed_row("s-rolled", with_type_counts=False),
    }
    for name, run in reads.items():
        decoded.clear()
        assert run(), name
        assert "log.jsonl" not in decoded, (name, decoded)
        assert len(decoded) < 12, (name, len(decoded))
    assert read.read_page("s-rolled", last - 2, last)["last_seq"] == last
    assert decoded
    assert [e.seq for e in handle.page(limit=3).entries] == [last, last - 1, last - 2]


def test_paging_a_rolled_unit_end_to_end_returns_every_seq_once(monkeypatch):
    handle = _log("s-rolled")
    _opened(handle)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1)
    for turn in range(1, 25):
        _turn(handle, turn)
    seqs, before = [], None
    while True:
        page = handle.page(before, limit=5)
        seqs += [entry.seq for entry in page.entries]
        before = page.next_before
        if before is None:
            break
    assert seqs == list(range(handle.last_seq, 0, -1))
    assert all(handle.get(seq).seq == seq for seq in range(1, handle.last_seq + 1))


def _rolled(monkeypatch, turns=24):
    handle = _log("s-rolled")
    _opened(handle)
    monkeypatch.setattr(store, "SEGMENT_ROLL_BYTES", 1)
    for turn in range(1, turns + 1):
        _turn(handle, turn)
    return handle


def test_a_missing_middle_segment_is_refused_by_the_tail_and_seeked_reads(monkeypatch):
    import pytest

    from kiro_crew.crew_log.errors import CrewLogError

    handle = _rolled(monkeypatch)
    paths = lg.segment_paths(lg.KIND_SESSION, "s-rolled")
    paths[len(paths) // 2].unlink()
    with pytest.raises(CrewLogError, match="not contiguous"):
        read.read_page("s-rolled", 1, 3)
    with pytest.raises(CrewLogError, match="not contiguous"):
        handle.get(int(paths[len(paths) // 2 + 1].name.split(".")[1]))
    with pytest.raises(CrewLogError, match="not contiguous"):
        handle.get(handle.last_seq)  # the seek lands past the gap, which it still owes
    with pytest.raises(CrewLogError, match="not contiguous"):
        read.read_page("s-rolled", handle.last_seq - 1, handle.last_seq)


def test_a_prefiltered_walk_of_a_rolled_unit_still_decodes_only_matches(monkeypatch):
    from kiro_crew.crew_log import store_handle

    handle = _rolled(monkeypatch)
    decoded: list[str] = []
    framer = store_handle._iter_entries_located

    def spy(path, *args, **kwargs):
        for item in framer(path, *args, **kwargs):
            decoded.append(item[0].type)
            yield item

    monkeypatch.setattr(store_handle, "_iter_entries_located", spy)
    found = list(handle.iter_from(1, strict_seq=False, contains=b'"turn/started"'))
    assert found and set(decoded) == {"turn/started"} and len(decoded) < handle.last_seq
