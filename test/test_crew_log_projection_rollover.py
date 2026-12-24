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
