"""How a start reads each unit's log for the session tree, with the fabric on.

It searches the bytes behind a unit's position for the tree's entry types, and decodes them
only where one may be.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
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
    _rotate,
    _unit,
    bytes_read,
    decoded,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import session_tree_projection_seed as seed
from kiro_crew.crew_log import tree_checkpoint_fabric
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES
from kiro_crew.session_ledger import _store_name

ADOPTED = (
    b'{"type":"session/adopted","seq":%d,"time":5,"src":"gateway","data":{"parent":{"slot":"p"}}}'
)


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


@pytest.mark.parametrize("meanwhile", ["grown", "cut"])
def test_a_log_that_changes_while_it_is_searched_is_decoded(
    meanwhile: str, monkeypatch: pytest.MonkeyPatch, decoded: Counter[str]  # noqa: F811
) -> None:
    """Another process may write it. The bytes searched then say nothing about a position."""
    _unit("s-a", "slot-a", 50)
    assert_drained()
    real = tree_checkpoint_fabric._first_and_last

    def searching(path: Path, start: int) -> Any:
        ends = real(path, start)
        if meanwhile == "grown":
            _raw_line("s-a", _text(200))
        else:
            (_dir("s-a") / ".cuts").write_text("2")
        return ends

    monkeypatch.setattr(tree_checkpoint_fabric, "_first_and_last", searching)
    decoded.clear()

    assert _read(monkeypatch, on=True)["full"] is True
    assert decoded[_store_name("s-a")] > 0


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
