"""A cached session fold is continued only while the records it consumed are still there.

The store's recovery paths cut a log back and reuse the freed seqs, in a file that then
looks appended to (``test_crew_log_cut_counter.py`` proves the hazard and pins the slot
memo's answer). This file pins the same rule for a cached SESSION bundle, through
``fold_session(since=)``, the warm session memo and the class cache -- and that an
uncut log keeps its warm reuse.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from crew_log_projection_helpers import (  # noqa: F401 -- fixtures are used by name
    GATEWAY,
    SESSION,
    _isolated_home,
    _log,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import read as crew_log_read
from kiro_crew.crew_log import store as crew_log_store

#: The folds a dead turn, its open call and a class move show up in.
_SEEN = ("status", "tools", "class")
_CHUNK = {"type": "message/chunk", "data": {"turn": 1, "delta": "aa"}, "ignorable": True}


def _counter():
    return lg.crew_log_path(lg.KIND_SESSION, SESSION).parent / crew_log_store._CUTS_FILE


def _crashed_mid_group() -> int:
    """A session whose writer died inside a chunk group; the log's tail seq.

    An opener stating a class, an open turn, an open tool call, and six chunk lines
    nothing cites: the shape a hard kill mid-group leaves. The repair drops the chunks
    and numbers its closers from the cut, so every chunk's seq is used again.
    """
    handle = _log()
    opened = {"agent": "kirocrew", "slot": "dashboard:1", "model": "opus", "cwd": "/w"}
    opened.update(owner="raymond", resumed=False)
    handle.append("session/opened", {**opened, "class": {"memory": "persistent"}}, src=GATEWAY)
    handle.append("turn/started", {"turn": 1, "actor": "user", "depth": 0}, src=GATEWAY)
    call = {"turn": 1, "name": "shell", "call_id": "c1", "server": "", "kind": ""}
    handle.append("tool/called", call, src=GATEWAY)
    handle.append_many([_CHUNK] * 6, src=GATEWAY)
    handle.release_ownership()
    return handle.last_seq


def _resumed_past(seq: int) -> None:
    """Repair the dead tail, then write until the log's tail passes *seq*.

    The first entry after the repair is a class move, so it lands on a seq the dropped
    chunks used: a fold that continues from *seq* never reads it.
    """
    handle = CrewLog.open(lg.KIND_SESSION, SESSION)
    try:
        assert handle.repair_interrupted_turn() == 2
        assert handle.last_seq < seq, "the repair did not cut the log back below the fold"
        _class_moved(handle)
        turn = 2
        while handle.last_seq <= seq:
            handle.append("turn/started", {"turn": turn, "actor": "user", "depth": 0}, src=GATEWAY)
            done = {"turn": turn, "stop_reason": "end_turn", "depth": 0, "duration_ms": 9}
            handle.append("turn/completed", done, src=GATEWAY)
            turn += 1
    finally:
        handle.release_ownership()


def _class_moved(handle: CrewLog) -> None:
    handle.append("session/class", {"memory": "persistent", "channel": True}, src=GATEWAY)


def _values(bundle: crew_log.SessionProjections) -> "dict[str, Any]":
    return {name: bundle.projection(name).value for name in _SEEN}


def _cold() -> "dict[str, Any]":
    return _values(crew_log.fold_session(SESSION, _SEEN))


def _walk_starts(monkeypatch: pytest.MonkeyPatch) -> "list[int]":
    """Record the seq every walk of a crew log starts from, from here on."""
    starts: list[int] = []
    real = CrewLog.iter_from

    def _spy(self, from_seq=1, *args, **kwargs):
        starts.append(from_seq)
        return real(self, from_seq, *args, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", _spy)
    return starts


# a cut that reuses seqs: warm equals cold


def test_a_bundle_folded_before_a_tail_repair_is_not_continued_across_it():
    """The hazard itself, on ``fold_session(since=)``.

    The bundle stands at the last dropped chunk. The repaired log climbs back past that
    seq, so the seq guard passes, and a continued fold would start above the closers and
    the class move that now hold the chunks' seqs.
    """
    tail = _crashed_mid_group()
    before = crew_log.fold_session(SESSION, _SEEN)
    assert before.last_seq == tail
    assert before.cuts is not None, "a new log has a counter, so the bundle has custody"

    _resumed_past(tail)

    after = crew_log.fold_session(SESSION, _SEEN, since=before)
    assert _values(after) == _cold()
    assert after.projection("status").value["turn_open"] is False
    assert after.projection("class").value["channel"] is True


def test_the_warm_session_memo_equals_a_cold_fold_across_a_tail_repair():
    """The panel's read: the memo holds the bundle a read made before the resume."""
    tail = _crashed_mid_group()
    assert crew_log.fold_session_warm(SESSION).bundle.last_seq == tail

    _resumed_past(tail)

    warm = crew_log.fold_session_warm(SESSION).bundle
    cold = crew_log.fold_session(SESSION, crew_log.EAGER_SESSION_FOLD_NAMES)
    for name in crew_log.EAGER_SESSION_FOLD_NAMES:
        assert warm.projection(name).value == cold.projection(name).value, name
    assert warm.projection("tools").value["open_calls"] == []


def test_a_reader_continuing_the_memo_cell_equals_a_cold_fold_across_a_tail_repair():
    """The root card's read: it continues the memo's cell and stores nothing into it."""
    tail = _crashed_mid_group()
    crew_log.fold_session_warm(SESSION)

    _resumed_past(tail)

    assert _values(crew_log.fold_session_from_memo(SESSION, _SEEN)) == _cold()


def test_the_recorded_class_sees_a_move_written_into_the_reused_seqs():
    """The read gate's record check: the cached answer is the cleared-cache answer."""
    tail = _crashed_mid_group()
    seen = crew_log_read.recorded_class(SESSION)
    assert seen is not None and seen["channel"] is False

    _resumed_past(tail)

    cached = crew_log_read.recorded_class(SESSION)
    crew_log_read.reset_class_bundles()
    assert cached == crew_log_read.recorded_class(SESSION)
    assert cached is not None and cached["channel"] is True


@pytest.mark.parametrize("warm", [True, False])
def test_a_cut_that_lands_while_a_pass_reads_is_folded_again(monkeypatch, warm):
    """The cut count is asked again after the pass, not only before it.

    The repair lands after the pass has walked its tail and before it hands back its
    bundle, so the state it holds is of records the log has dropped: a warm pass
    stands on the dropped chunks, and a cold one has read them. The count read after the
    pass differs, and the pass is retried cold instead of being served and kept.
    """
    tail = _crashed_mid_group()
    before = crew_log.fold_session(SESSION, _SEEN)
    handle = CrewLog.open(lg.KIND_SESSION, SESSION)
    handle.append_many([_CHUNK], src=GATEWAY)
    handle.release_ownership()
    real = CrewLog.iter_from
    landed = []

    def _cut_after(self, *args, **kwargs):
        yield from real(self, *args, **kwargs)
        if not landed:
            landed.append(True)
            _resumed_past(tail + 1)

    with monkeypatch.context() as scoped:
        scoped.setattr(CrewLog, "iter_from", _cut_after)
        after = crew_log.fold_session(SESSION, _SEEN, since=before if warm else None)

    assert landed, "the pass walked nothing, so no cut landed inside it"
    assert _values(after) == _cold()
    assert after.projection("class").value["channel"] is True


@pytest.mark.parametrize("counter", ["absent", "mid-cut", "retired-by-the-cut"])
def test_a_cut_the_counter_cannot_prove_is_not_continued_either(counter):
    """Either reading ``None`` proves nothing, so the files have to be untouched.

    ``absent`` is a log written before the counter existed, whose first cut is this
    repair. ``mid-cut`` is a bundle folded while another cut was in flight.
    ``retired-by-the-cut`` is a cut whose counter could not be raised and was removed
    instead. None of them leaves two equal settled counts, and the repaired file has
    grown, so each folds the log again.
    """
    tail = _crashed_mid_group()
    if counter == "absent":
        _counter().unlink()
    elif counter == "mid-cut":
        _counter().write_text("7\n")
    before = crew_log.fold_session(SESSION, _SEEN)
    assert (before.cuts is None) == (counter != "retired-by-the-cut")

    _resumed_past(tail)
    if counter == "retired-by-the-cut":
        _counter().unlink()

    assert _values(crew_log.fold_session(SESSION, _SEEN, since=before)) == _cold()


def test_a_bundle_that_lost_custody_is_not_continued_over_a_rewritten_prefix():
    """A bundle holding no count, over a counter that reads: unproven, not equal.

    A folded record carries other bytes and the file is taller, which the stats see.
    """
    tail = _crashed_mid_group()
    before = replace(crew_log.fold_session(SESSION, _SEEN), cuts=None)

    path = lg.crew_log_path(lg.KIND_SESSION, SESSION)
    path.write_bytes(path.read_bytes().replace(b'"name":"shell"', b'"name":"other"'))
    handle = CrewLog.open(lg.KIND_SESSION, SESSION)
    handle.append("turn/completed", {"turn": 1, "stop_reason": "end_turn"}, src=GATEWAY)
    handle.release_ownership()
    assert handle.last_seq > tail

    after = crew_log.fold_session(SESSION, _SEEN, since=before)
    assert _values(after) == _cold()
    assert [call["name"] for call in after.projection("tools").value["open_calls"]] == ["other"]


# an uncut log keeps its warm reuse


def test_an_uncut_log_is_still_continued_from_the_cached_bundle(monkeypatch):
    """The cost the rule must not add: an append is not a cut.

    Every walk starts at or above the seq the bundle stands at, through the direct
    call, the warm memo and the class cache alike.
    """
    tail = _crashed_mid_group()
    first = crew_log.fold_session(SESSION, _SEEN)
    crew_log.fold_session_warm(SESSION)
    crew_log_read.recorded_class(SESSION)
    handle = CrewLog.open(lg.KIND_SESSION, SESSION)
    _class_moved(handle)
    handle.release_ownership()

    starts = _walk_starts(monkeypatch)
    second = crew_log.fold_session(SESSION, _SEEN, since=first)
    warm = crew_log.fold_session_warm(SESSION).bundle
    recorded = crew_log_read.recorded_class(SESSION)

    assert len(starts) == 3 and min(starts) >= tail, f"a warm read walked the prefix: {starts}"
    assert second.cuts == first.cuts
    assert _values(second) == _cold()
    assert warm.projection("class").value["channel"] is True
    assert recorded is not None and recorded["channel"] is True


def test_an_untouched_log_with_no_counter_is_still_served_from_the_bundle(monkeypatch):
    """Unproven is not refused: files that did not move are the proof."""
    _crashed_mid_group()
    _counter().unlink()
    first = crew_log.fold_session(SESSION, _SEEN)
    assert first.cuts is None

    starts = _walk_starts(monkeypatch)
    assert crew_log.fold_session(SESSION, _SEEN, since=first) == first
    assert starts == []
