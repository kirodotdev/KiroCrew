"""A work-board savepoint written before event lines kept the store's bound is not resumed.

The ``work`` fold now keeps a report's event line up to ``WORK_EVENT_TEXT_LIMIT``, the
store's own bound, where the older build cut it at the shared ``TEXT_LIMIT``. A slot
savepoint that older build wrote holds the cut line; if this build admits it, it keeps
serving the cut line where a fold from empty serves the whole one, and
``rebuild_from_projection`` copies it back into the ledger, for the life of the unit.
``crew-log-projection.md`` section 7: "any change to what a fold's ``start`` or
``step`` stores moves that fold's version".

The older build is reproduced in-process: its cut (the shared width for ``event``) and
the version it stamped on its files. Counted: characters of each report line after a
restart against the cold fold's. Real store, real read path, a fixed clock.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import checkpoint as savepoints
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_work
from kiro_crew.crew_log.projection_catalogue import _FOLD_STATE_VERSION_BASE
from kiro_crew.crew_log.projection_readers import _slot_units_for_fold
from kiro_crew.crew_log.projection_values import TEXT_LIMIT
from kiro_crew.crew_log.projection_work import WORK_EVENT_TEXT_LIMIT

SLOT = "member-event-line-board"
UNIT = "acp-event-line-board"
#: The ``state_version`` the work fold's savepoints carried on the build that cut lines.
_OLDER_BUILD = _FOLD_STATE_VERSION_BASE + 3
ITEMS = 3
#: A report line longer than the shared width and inside the store's bound.
_LINE = ("the retry loop re-reads the token on every attempt; " * 9)[:480]


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    from kiro_crew.crew_log import store as crew_log_store

    ticks = itertools.count(1_700_000_000_000, 1_000)
    _floor_monkeypatch.setattr(
        crew_log_store, "now_ms", lambda: next(ticks)  # flake-ok: a fixed clock pin
    )
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    for handle in _handles.values():
        handle.release_ownership()
    _handles.clear()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    crew_log_emit.reset_caches()


_handles: "dict[str, CrewLog]" = {}


def _record(actor: str, action: str, item_id: str, **fields: Any) -> None:
    data: dict[str, Any] = {"slot": SLOT, "actor": actor, "by": SLOT, "action": action}
    data.update(item_id=item_id, **fields)
    _handles[UNIT].append("work/recorded", data, src="gateway")
    session_ledger.note_work_unit_recorded(SLOT, UNIT)


def _created_then_reported(item_id: str) -> None:
    _record("conductor", "create", item_id, title=f"item {item_id}")
    _record(
        "worker",
        "report",
        item_id,
        status="progress",
        summary=_LINE,
        event_kind="report",
        event=_LINE,
    )


def _read() -> Any:
    units = _slot_units_for_fold(SLOT, "work")
    return crew_log.fold_slot_warm("work", units, slot=SLOT).state


def _cold() -> Any:
    return crew_log.fold_slot_checkpoint("work", (UNIT,), slot=SLOT).state


def _line_lengths(state: Any) -> "dict[str, list[int]]":
    return {
        key: [len(event["text"]) for event in item["events"] if event["kind"] == "report"]
        for key, item in state["items"].items()
    }


def test_a_savepoint_from_before_whole_event_lines_is_not_resumed(_floor_monkeypatch):
    """Red on the old version: every item keeps the line the old build cut."""
    assert TEXT_LIMIT < len(_LINE) <= WORK_EVENT_TEXT_LIMIT
    _floor_monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 2)
    _handles[UNIT] = CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=SLOT)
    real_version = savepoints.fold_state_version

    with pytest.MonkeyPatch.context() as older_build:
        older_build.setitem(projection_work._WORK_TEXT_LIMITS, "event", TEXT_LIMIT)
        older_build.setattr(
            savepoints,
            "fold_state_version",
            lambda fold: _OLDER_BUILD if fold == "work" else real_version(fold),
        )
        for n in range(ITEMS):
            _created_then_reported(f"it_0000bb{n:02d}")
        cut = _line_lengths(_read())
        assert set(map(tuple, cut.values())) == {(TEXT_LIMIT,)}, "the older build's cut"
    assert savepoints.slot_checkpoint_path(lg.KIND_SESSION, UNIT, "work").is_file()

    crew_log.forget_slot_folds()  # the restart into this build
    served = _line_lengths(_read())
    cold = _line_lengths(_cold())

    assert len(cold) == ITEMS and set(map(tuple, cold.values())) == {(len(_LINE),)}, cold
    wrong = sorted(key for key in cold if served.get(key) != cold[key])
    assert wrong == [], f"{len(wrong)} of {ITEMS} items still read the old build's cut: {served}"
