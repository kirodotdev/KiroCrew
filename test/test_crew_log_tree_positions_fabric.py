"""How far each unit's log was read, in the session tree's checkpoint, with the fabric on.

A start searches the bytes behind a unit's position for the tree's entry types, and decodes
them only where one may be. The folding thread moves a unit's position along with its
savepoint, and to the end of its log when it closes.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from crew_log_drain import assert_drained
from test_session_tree_projection_watermark import (  # noqa: F401 -- fixtures register by import
    _assert_same_as_full_read,
    _boot,
    _creator,
    _dir,
    _isolated_home,
    _log_size,
    _parent,
    _raw_line,
    _replace_inode,
    _rotate,
    _shrink,
    _small_append,
    _unit,
    bytes_read,
    decoded,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, eager, emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import session_tree_projection_seed as seed
from kiro_crew.crew_log import tree_checkpoint_fabric
from kiro_crew.crew_log.checkpoint import MIN_ADVANCE_ENTRIES
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES
from kiro_crew.crew_log.session_tree_projection import SessionTreeProjection
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import default_timeout

GATEWAY = "gateway"
ADOPTED = (
    b'{"type":"session/adopted","seq":%d,"time":5,"src":"gateway","data":{"parent":{"slot":"p"}}}'
)


@pytest.fixture(autouse=True)
def _no_folder_left(_isolated_home: None) -> Iterator[None]:  # noqa: F811
    eager.stop_for_tests()
    crew_log.forget_session_folds()
    yield
    eager.stop_for_tests()
    crew_log.forget_session_folds()
    crew_log.forget_slot_folds()


# --------------------------------------------------------------------------- #
# A start
# --------------------------------------------------------------------------- #


def _path(sid: str = "s-a") -> Path:
    return _dir(sid) / "log.jsonl"


def _text(size: int) -> bytes:
    """A message line that is *size* bytes long with its newline, at any seq under 1,000."""
    frame = b'{"type":"message/user","seq":%d,"time":1,"src":"gateway","data":{"text":""}}'
    return frame.replace(b'""', b'"' + b"x" * (size - len(frame % 100) - 1) + b'"')


def _plain(filler: int) -> "Callable[[], None]":
    return lambda: _unit("s-a", "slot-a", filler) and None


def _with(*lines: bytes, filler: int = 98) -> "Callable[[], None]":
    """A unit of *filler* entries and then *lines*; the first of them has seq 100."""

    def build() -> None:
        _unit("s-a", "slot-a", filler)
        for line in lines:
            _raw_line("s-a", line)

    return build


def _rolled() -> None:
    _unit("s-a", "slot-a", 200)
    _rotate("s-a")


def _no_counter() -> None:
    _unit("s-a", "slot-a", 50)
    (_dir("s-a") / ".cuts").unlink()


def _needle_over_two_blocks() -> None:
    """An adoption whose type name starts in the first block read and ends in the second."""
    _unit("s-a", "slot-a", 98)
    at = MAX_ENTRY_BYTES - ADOPTED.index(b"adopted")
    _raw_line("s-a", _text(at - _path().stat().st_size))
    assert _path().stat().st_size == at
    _raw_line("s-a", ADOPTED)


def _no_newline() -> None:
    _unit("s-a", "slot-a", 50)
    _raw_line("s-a", b'{"type":"turn/refused","seq":%d,"time":9,"src":"gateway","data":{}}', False)


def _another_units_log() -> None:
    _unit("s-a", "slot-a", 50)
    _unit("s-b", "slot-b", 50)
    _path("s-a").write_bytes(_path("s-b").read_bytes())


def _only_a_header() -> None:
    CrewLog.create(lg.KIND_SESSION, "s-a", owner="o", agent="kirocrew", slot="slot-a")


DAMAGED = b'{"type":"turn/started","seq":%d,"ti'
SAYS_ADOPTED = (
    b'{"type":"message/user","seq":%d,"time":1,"src":"gateway","data":{"text":"session/adopted"}}'
)

#: Each log; whether its bytes alone answer for it, or ``None`` where no read decodes an
#: entry of it; whether both reads leave one position.
LOGS: "dict[str, tuple[Callable[[], None], bool | None, bool]]" = {
    "short": (_plain(3), True, True),
    "many-blocks": (_plain(2000), True, True),
    "a-line-over-two-blocks": (_with(*[_text(40_000)] * 4), True, True),
    "the-largest-line": (_with(_text(MAX_ENTRY_BYTES), _text(200)), True, True),
    "two-segments": (_rolled, True, True),
    "no-cut-counter": (_no_counter, True, True),
    # The decoding read goes no further than damage, and reads the whole log each time.
    "a-damaged-line": (_with(DAMAGED, _text(200)), True, False),
    "adopted": (_with(ADOPTED), False, True),
    "adopted-before-much-else": (_with(ADOPTED, *[_text(50_000)] * 3), False, True),
    "a-type-name-over-two-blocks": (_needle_over_two_blocks, False, True),
    "a-message-that-quotes-a-type": (_with(SAYS_ADOPTED), False, True),
    "a-line-over-the-limit": (_with(_text(MAX_ENTRY_BYTES + 1), _text(200)), False, True),
    "no-newline-at-the-end": (_no_newline, False, True),
    "another-units-log": (_another_units_log, None, True),
    "only-a-header": (_only_a_header, None, True),
}


def _read(monkeypatch: pytest.MonkeyPatch, on: bool, mark: Any = None) -> Any:
    """``_read_unit``'s whole answer for ``s-a`` with the switch *on* or off."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if on else "0")
    try:
        read = seed._read_unit("s-a", _dir("s-a"), mark, 64, set())
    except (OSError, ValueError, lg.CrewLogError) as exc:
        return type(exc)
    names = ("mark", "edge", "spawns", "cut", "hit_cap", "full", "edge_fault", "spawn_fault")
    return {name: getattr(read, name, False) for name in names}


def _same(one: Any, other: Any, mark: bool) -> bool:
    if mark or isinstance(one, type) or isinstance(other, type):
        return one == other
    return {**one, "mark": None} == {**other, "mark": None}


@pytest.mark.parametrize("log", LOGS)
def test_a_start_reads_the_same_from_a_log_as_bytes_and_decoded(
    log: str, monkeypatch: pytest.MonkeyPatch, decoded: Counter[str]  # noqa: F811
) -> None:
    build, as_bytes, same_mark = LOGS[log]
    build()
    assert_drained()
    off = _read(monkeypatch, on=False)
    decoded.clear()

    on = _read(monkeypatch, on=True)

    assert _same(on, off, same_mark), (on, off)
    assert (decoded[_store_name("s-a")] == 0) is (as_bytes is not False)


@pytest.mark.parametrize("segments", [1, 2])
@pytest.mark.parametrize(
    ("appended", "as_bytes"),
    [
        ([_text(200)], True),
        ([_text(60_000)] * 3, True),
        ([_text(200), ADOPTED, _text(200)], False),
        ([SAYS_ADOPTED], False),
        ([_text(MAX_ENTRY_BYTES + 1)], False),
    ],
    ids=["one-line", "over-a-block", "adopted", "quoted", "over-the-limit"],
)
def test_a_start_goes_on_from_a_position_as_a_decoding_read_does(
    appended: "list[bytes]",
    as_bytes: bool,
    segments: int,
    monkeypatch: pytest.MonkeyPatch,
    decoded: Counter[str],  # noqa: F811
    bytes_read: Counter[str],  # noqa: F811
) -> None:
    _unit("s-a", "slot-a", 900)
    if segments == 2:
        _rotate("s-a")
    assert_drained()
    newest = next(_dir("s-a").glob("log.*.jsonl"), _path())
    mark = _read(monkeypatch, on=False)["mark"]
    with open(newest, "ab") as raw:
        raw.writelines(line % (mark[3] + n) + b"\n" for n, line in enumerate(appended, 1))
    behind = newest.stat().st_size - mark[2]
    off = _read(monkeypatch, on=False, mark=mark)
    decoded.clear()
    bytes_read.clear()

    on = _read(monkeypatch, on=True, mark=mark)

    assert on == off
    assert on["full"] is False or not as_bytes
    assert (decoded[_store_name("s-a")] == 0) is as_bytes
    if as_bytes:  # the header proves the unit; no other line in front of the position is read
        assert bytes_read[_store_name("s-a")] < behind + 20_000 < _log_size("s-a")


def test_a_position_whose_record_is_gone_is_not_gone_on_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rewritten in place, no shorter: only the record at the position can tell."""
    _unit("s-a", "slot-a", 300)
    assert_drained()
    mark = _read(monkeypatch, on=True)["mark"]
    lines = _path().read_bytes().splitlines(keepends=True)
    adopted = (ADOPTED % 100).replace(b'"p"', b'"%s"' % (b"p" * 90)) + b"\n"
    kept = b"".join(lines[:100]) + adopted + b"".join(lines[100:-1])
    with open(_path(), "r+b") as raw:
        raw.write(kept)
        raw.truncate()
    assert _path().stat().st_ino == mark[6] and _path().stat().st_size >= mark[7]

    on = _read(monkeypatch, on=True, mark=mark)

    assert on == _read(monkeypatch, on=False, mark=mark)
    assert on["edge"] is not None


def test_a_torn_tail_is_cut_off_by_the_start_that_finds_it(
    fabric_off_and_on: bool, decoded: Counter[str]  # noqa: F811
) -> None:
    _unit("s-a", "slot-a", 50)
    assert_drained()
    whole = _path().read_bytes()
    with open(_path(), "ab") as raw:
        raw.write(b'{"type":"turn/started","se')
    decoded.clear()

    read = seed._read_unit("s-a", _dir("s-a"), None, 64, set())

    assert _path().read_bytes() == whole
    assert decoded[_store_name("s-a")] > 0
    assert read.mark is None, "its bytes moved during the read"


def test_a_start_decodes_no_log_without_an_entry_of_the_tree(
    fabric_off_and_on: bool, decoded: Counter[str]  # noqa: F811
) -> None:
    for n in range(3):
        _unit(f"s-{n}", f"slot-{n}", 400)
    _creator("s-c", "slot-c", 400, ["W1"])
    assert_drained()
    _boot()  # no checkpoint yet: this one leaves no position
    decoded.clear()

    booted = _boot()

    read = {n: decoded[_store_name(f"s-{n}")] for n in range(3)}
    assert set(read.values()) == ({0} if fabric_off_and_on else {401})
    assert decoded[_store_name("s-c")] >= 400, "it holds a spawn"
    assert set(booted._marks) == {"s-0", "s-1", "s-2", "s-c"}
    assert _parent(booted, "W1") == "slot-c"
    _assert_same_as_full_read(booted)


# --------------------------------------------------------------------------- #
# The folding thread
# --------------------------------------------------------------------------- #


def _started() -> SessionTreeProjection:
    """This process's tree, seeded from what the store holds now."""
    stp.reset_for_tests()
    tree = stp.projection()
    tree.ensure_seeded()
    return tree


def _opened(sid: str, slot: str, filler: int) -> CrewLog:
    """A unit the held tree was told of, as the emitter tells it."""
    log = _unit(sid, slot, filler)
    stp.record_opened(sid, slot, 1, None, None)
    return log


def _folded(log: CrewLog, entry_type: str = "session/closed") -> None:
    """One more entry of *log*, and the folding thread's pass for it."""
    closing = entry_type == "session/closed"
    data = {"reason": "retired"} if closing else {"turn": 1, "actor": "user", "depth": 0}
    entry = log.append(entry_type, data, src=GATEWAY)
    eager.note_commit(log.id, entry.type, entry.seq)
    assert eager.drain(default_timeout())


@pytest.fixture
def searched(monkeypatch: pytest.MonkeyPatch) -> "list[int]":
    """How many lines each search of a log's bytes covered."""
    covered: "list[int]" = []
    real = tree_checkpoint_fabric._first_and_last

    def searching(path: Path, start: int) -> Any:
        covered.append(path.read_bytes()[start:].count(b"\n"))
        return real(path, start)

    monkeypatch.setattr(tree_checkpoint_fabric, "_first_and_last", searching)
    return covered


def test_a_unit_that_closed_is_not_read_by_the_next_start(
    fabric_off_and_on: bool, bytes_read: Counter[str]  # noqa: F811
) -> None:
    tree = _started()
    _folded(_opened("s-a", "slot-a", 30))
    tree.flush_checkpoint()
    assert_drained()
    bytes_read.clear()

    booted = _boot()

    assert (bytes_read[_store_name("s-a")] == 0) is fabric_off_and_on
    _assert_same_as_full_read(booted)


@pytest.mark.parametrize("held", [False, True], ids=["from-the-top", "from-a-position"])
def test_the_position_a_close_leaves_is_a_starts(
    held: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    if held:
        log = _unit("s-a", "slot-a", 2000)
        _boot()
        _boot()
        tree = _started()
        before = tree._marks["s-a"]
        for _ in range(3):
            _small_append(log)
    else:
        tree, before = _started(), None
        log = _opened("s-a", "slot-a", 30)
    _folded(log)
    assert_drained()

    assert tree._marks["s-a"] != before
    assert tree._marks["s-a"] == _read(monkeypatch, on=False, mark=before)["mark"]


@pytest.mark.parametrize("filler", [300, 1200])
def test_a_long_log_costs_what_was_appended_since_its_last_savepoint(
    filler: int, runtime_fabric_on: None, searched: "list[int]"
) -> None:
    log = _unit("s-a", "slot-a", filler)
    _boot()
    _boot()
    tree = _started()
    _folded(log, "turn/started")  # the unit's first pass here, which writes its savepoint
    at = tree._marks["s-a"][3]
    assert at == log.last_seq
    searched.clear()
    for _ in range(MIN_ADVANCE_ENTRIES - 2):
        _small_append(log)
    _folded(log, "turn/started")
    assert searched == [], "no savepoint is due yet"

    _folded(log, "turn/started")

    assert tree._marks["s-a"][3] == log.last_seq == at + MIN_ADVANCE_ENTRIES
    assert searched == [MIN_ADVANCE_ENTRIES + 1], "the record at the position, and the new ones"
    _folded(log)
    assert searched == [MIN_ADVANCE_ENTRIES + 1, 2]


def test_a_log_with_much_behind_its_position_is_left_to_the_next_start(
    runtime_fabric_on: None, searched: "list[int]"
) -> None:
    tree = _started()
    _folded(_opened("s-a", "slot-a", tree_checkpoint_fabric.FOLLOW_ENTRIES))
    assert searched == []
    assert "s-a" not in tree._marks


@pytest.mark.parametrize("change", [_rotate, _shrink, _replace_inode, "cut", "older"])
def test_a_log_that_is_not_the_one_read_is_left_to_the_next_start(
    change: Any, runtime_fabric_on: None, searched: "list[int]"
) -> None:
    _unit("s-a", "slot-a", 300)
    if change == "older":  # the older of two segments is another file by the close
        _rotate("s-a")
        change = _replace_inode
    _boot()
    _boot()
    tree = _started()
    before = tree._marks["s-a"]
    if change == "cut":
        cuts = _dir("s-a") / ".cuts"
        cuts.write_text(str(int(cuts.read_text()) + 2))
    else:
        change("s-a")
    assert_drained()
    log = CrewLog.open(lg.KIND_SESSION, "s-a")
    searched.clear()

    _folded(log)

    assert searched == []
    assert tree._marks["s-a"] == before


def test_a_position_arms_no_save_and_is_in_the_file_after_a_clean_stop(
    runtime_fabric_on: None, searched: "list[int]"
) -> None:
    tree = _started()
    log = _opened("s-a", "slot-a", 30)
    tree.flush_checkpoint()
    with tree._lock:
        tree._write_scheduled = False
    _folded(log)
    assert tree._dirty is True and tree._write_scheduled is False
    searched.clear()

    assert emit.drain_for_shutdown(default_timeout())

    assert _started()._marks == {"s-a": tree._marks["s-a"]}
    assert searched == []


def test_an_entry_another_process_wrote_is_read_by_the_next_start(
    runtime_fabric_on: None,
) -> None:
    """The held tree was told of the unit and not of the adoption in its log."""
    tree = _started()
    log = _opened("s-a", "slot-a", 30)
    log.append("session/adopted", {"parent": {"slot": "slot-b"}}, src=GATEWAY)
    _folded(log)
    assert _parent(tree, "slot-a") is None
    assert "s-a" not in tree._marks
    tree.flush_checkpoint()
    _unit("s-b", "slot-b", 1)
    assert_drained()

    assert _parent(_boot(), "slot-a") == "slot-b"


@pytest.mark.parametrize("held", ["a decision", "a spawn"])
def test_an_entry_the_log_does_not_hold_is_dropped_by_the_next_start(
    held: str, runtime_fabric_on: None
) -> None:
    tree = _started()
    log = _opened("s-a", "slot-a", 30)
    _opened("s-b", "slot-b", 1)
    if held == "a decision":
        stp.record_adopted("s-a", "slot-a", 5, "slot-b", 20)
    else:
        stp.record_spawned("s-a", "slot-a", "slot-b", 5, 20)
    _folded(log)
    assert "s-a" not in tree._marks
    tree.flush_checkpoint()
    assert_drained()

    _assert_same_as_full_read(_boot())


@pytest.mark.parametrize("meanwhile", ["evicted", "forgotten", "forgotten-new", "grown", "cut"])
def test_what_happens_to_a_unit_during_the_read_outlives_it(
    meanwhile: str, runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _unit("s-a", "slot-a", 300)
    _boot()
    if meanwhile != "forgotten-new":
        _boot()
    tree = _started()
    if meanwhile == "forgotten-new":
        tree._marks.clear()
    before = tree._marks.get("s-a")
    real = tree_checkpoint_fabric._first_and_last

    def reading(path: Path, start: int) -> Any:
        ends = real(path, start)
        if meanwhile == "evicted":  # main takes the position away with the evidence
            tree._marks.pop("s-a")
        elif meanwhile == "grown":
            _raw_line("s-a", _text(200))
        elif meanwhile == "cut":
            (_dir("s-a") / ".cuts").write_text("2")
        else:
            tree.forget("s-a")
        return ends

    monkeypatch.setattr(tree_checkpoint_fabric, "_first_and_last", reading)
    _folded(log)

    assert tree._marks.get("s-a") == (before if meanwhile in ("grown", "cut") else None)


def test_a_log_removed_before_its_last_pass_is_passed_over(
    runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _started()
    log = _opened("s-a", "slot-a", 30)
    crew_log.fold_session_warm("s-a")
    monkeypatch.setattr(tree_checkpoint_fabric, "_store_name", lambda sid: "gone")

    tree_checkpoint_fabric.follow("s-a", log.last_seq, True)

    assert "s-a" not in tree._marks


@pytest.mark.parametrize("state", ["not loaded", "not seeded", "given up", "not in it"])
def test_no_position_is_given_without_a_tree_that_holds_the_unit(
    state: str,
    runtime_fabric_on: None,
    searched: "list[int]",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _started()
    log = _unit("s-a", "slot-a", 30)
    if state != "not in it":
        stp.record_opened("s-a", "slot-a", 1, None, None)
    if state == "not loaded":
        monkeypatch.delitem(sys.modules, "kiro_crew.crew_log.session_tree_projection")
    elif state == "not seeded":
        tree._seeded = False
        tree._root = None
    elif state == "given up":
        monkeypatch.setattr(SessionTreeProjection, "seed_given_up", property(lambda self: True))

    _folded(log)

    assert searched == []
    assert "s-a" not in tree._marks
    assert os.path.exists(_path())
