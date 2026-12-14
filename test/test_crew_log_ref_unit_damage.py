"""A record whose ``ref.unit`` is not a string reads as damage, like any other wrong ref.

``Entry.from_dict`` answers ``None`` for a line it cannot use, and every reader of a
crew log file relies on that to skip the line. A ``ref.unit`` holding a JSON array or
object must take the same road as a wrong string, and the writer must refuse it with the
refusal it already gives for a wrong unit name.
"""

from __future__ import annotations

import json

import crew_log_core_helpers
import pytest
from crew_log_core_helpers import CREW, _crew, _log_bytes

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, CrewLogError, Ref, store
from kiro_crew.crew_log.schema import Entry

# The shared autouse fixture, bound here by name so pytest registers it for this module.
_isolated_home = crew_log_core_helpers._isolated_home

_UNHASHABLE_UNITS = [[], ["crew"], {}, {"unit": "crew"}]


def _answer(call):
    """What *call* returns, or ``raised <TypeName>``: a stray exception reads as a wrong answer."""
    try:
        return call()
    except Exception as exc:
        return f"raised {type(exc).__name__}"


def _refusal(call):
    """The ``(code, field)`` of the crew log refusal *call* raises, else what happened instead."""
    try:
        call()
    except CrewLogError as exc:
        return (exc.code, exc.field)
    except Exception as exc:
        return f"raised {type(exc).__name__}"
    return "no refusal"


def _record(seq: int, unit: object) -> dict:
    return {
        "type": "item/opened",
        "seq": seq,
        "time": 1,
        "src": "gateway",
        "ref": {"unit": unit, "id": CREW, "from": 1},
        "data": {},
    }


def _replace_line(index: int, record: dict) -> None:
    """Swap line *index* of the crew's file (0 is the header) for *record*."""
    path = lg.crew_log_path(lg.KIND_CREW, CREW)
    lines = path.read_bytes().split(b"\n")
    lines[index] = json.dumps(record).encode("utf-8")
    path.write_bytes(b"\n".join(lines))


@pytest.mark.parametrize("unit", _UNHASHABLE_UNITS)
def test_a_record_whose_ref_unit_is_an_array_or_object_reads_as_none(unit):
    assert _answer(lambda: Entry.from_dict(_record(2, unit))) is None


@pytest.mark.parametrize("unit", _UNHASHABLE_UNITS)
def test_a_ref_whose_unit_is_an_array_or_object_is_refused_as_a_bad_ref(unit):
    refusal = _refusal(lambda: Ref.from_dict({"unit": unit, "id": CREW, "from": 1}))
    assert refusal == (lg.CODE_BAD_REF, "unit")


@pytest.mark.parametrize("unit", ["swarm", "", "Crew", None, 7, True, 1.5])
def test_a_ref_unit_that_is_a_wrong_string_or_a_hashable_non_string_is_still_refused(unit):
    assert _answer(lambda: Entry.from_dict(_record(2, unit))) is None
    assert _refusal(lambda: Ref(unit, CREW, 1)) == (lg.CODE_BAD_REF, "unit")


@pytest.mark.parametrize("unit", sorted(lg.KINDS))
def test_a_healthy_ref_still_parses(unit):
    entry = Entry.from_dict(_record(2, unit))
    assert entry is not None
    assert entry.ref == Ref(unit, CREW, 1)
    assert entry.ref.to_dict() == {"unit": unit, "id": CREW, "from": 1}


@pytest.mark.parametrize("unit", _UNHASHABLE_UNITS)
def test_an_interior_line_with_an_unhashable_ref_unit_is_skipped_by_every_read(unit):
    crew = _crew()
    for index in range(3):
        crew.append("activity/tick", {"i": index}, src="gateway")
    _replace_line(2, _record(2, unit))
    damaged = _log_bytes(lg.KIND_CREW, CREW)

    def _read(start):
        return [entry.seq for entry in CrewLog.open(lg.KIND_CREW, CREW).iter_from(start)]

    assert _answer(lambda: _read(1)) == [1, 3]
    assert _answer(lambda: _read(3)) == [3]
    assert _answer(lambda: CrewLog.open(lg.KIND_CREW, CREW).last_seq) == 3
    appended = _answer(
        lambda: CrewLog.open(lg.KIND_CREW, CREW).append("activity/tick", {}, src="gateway")
    )
    assert getattr(appended, "seq", appended) == 4
    assert _log_bytes(lg.KIND_CREW, CREW).startswith(damaged)


@pytest.mark.parametrize("unit", _UNHASHABLE_UNITS + ["swarm"])
def test_a_first_entry_with_a_bad_ref_unit_reads_as_a_line_that_is_there_and_unusable(unit):
    crew = _crew()
    crew.append("activity/tick", {"i": 0}, src="gateway")
    _replace_line(1, _record(1, unit))

    read = _answer(lambda: store.read_head(lg.crew_log_path(lg.KIND_CREW, CREW)))

    assert isinstance(read, tuple)
    header, entry, has_line = read
    assert header is not None and header["id"] == CREW
    assert entry is None
    assert has_line is True


def test_a_first_entry_with_a_healthy_ref_is_read_by_the_head_read():
    crew = _crew()
    crew.append("activity/tick", {"i": 0}, src="gateway")
    _replace_line(1, _record(1, "crew"))

    _header, entry, has_line = store.read_head(lg.crew_log_path(lg.KIND_CREW, CREW))

    assert has_line is True
    assert entry is not None and entry.ref == Ref("crew", CREW, 1)


@pytest.mark.parametrize("unit", _UNHASHABLE_UNITS + ["swarm"])
def test_the_writer_refuses_a_bad_ref_unit_and_writes_nothing(unit):
    crew = _crew()
    crew.append("activity/tick", {"i": 0}, src="gateway")
    before = _log_bytes(lg.KIND_CREW, CREW)

    ref = {"unit": unit, "id": CREW, "from": 1}
    refusal = _refusal(lambda: crew.append("item/opened", {}, src="gateway", ref=ref))

    assert refusal == (lg.CODE_BAD_REF, "unit")
    assert _log_bytes(lg.KIND_CREW, CREW) == before
