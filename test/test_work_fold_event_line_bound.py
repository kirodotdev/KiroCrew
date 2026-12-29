"""A work-board event line comes back as long as the store kept it.

The store keeps an item's event line (a report's summary, a decision, a steer) up
to ``MAX_EVENT_TEXT_CHARS``, and the ``work`` fold declares the same bound as
``WORK_EVENT_TEXT_LIMIT``. The ledger's files are a cache of that fold:
``rebuild_from_projection`` rewrites every item's event log from it. These tests
drive the real report route into real crew-log units in a temporary home and count
the characters of each report line the fold, the rebuilt ledger and a resumed
savepoint hand back. They count characters, never time.
"""

from __future__ import annotations

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _board, _real_units, _report

from kiro_crew import crew_log as lg
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import checkpoint as savepoints
from kiro_crew.crew_log import projection, projection_work
from kiro_crew.crew_log.projection_catalogue import _FOLD_STATE_VERSION_BASE
from kiro_crew.crew_log.projection_values import TEXT_LIMIT
from kiro_crew.crew_log.projection_work import WORK_EVENT_TEXT_LIMIT

_isolated = work_ledger_projection_helpers._isolated

#: A worker's report: past the shared label width, inside the store's bound.
_SUMMARY = (
    "Root cause: the board fold read the event line through the shared label "
    "coercion, which cuts every string at 200 characters, before its own 500 slice "
    "ran. Fixed by reading it through the fold's per-field text helper. Tests: "
    "pytest test/test_work_fold_event_line_bound.py -q -> 3 passed. Risk: none "
    "beyond one cold refold of each board's savepoint. Next: drive CI green."
)

#: The ``state_version`` the work fold's savepoints carried while lines were cut.
_CUTTING_BUILD_VERSION = _FOLD_STATE_VERSION_BASE + 3


def _folded_report_lines(item_id: str) -> list[str]:
    folded = projection.read_slot_projection(CONDUCTOR, "work").value
    [item] = [row for row in folded["items"] if row["item_id"] == item_id]
    return [event["text"] for event in item["events"] if event["kind"] == "report"]


def _ledger_report_lines(item_id: str) -> list[str]:
    return [e.text for e in wl.read_events(CONDUCTOR, item_id) if e.kind == "report"]


@pytest.mark.asyncio
async def test_the_work_fold_serves_a_report_line_whole(monkeypatch):
    assert TEXT_LIMIT < len(_SUMMARY) <= min(WORK_EVENT_TEXT_LIMIT, wl.MAX_EVENT_TEXT_CHARS)
    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": _SUMMARY})
    assert status == 200, body

    assert [len(line) for line in _folded_report_lines(item_id)] == [len(_SUMMARY)]


@pytest.mark.asyncio
async def test_a_rebuild_keeps_the_report_line_the_store_kept(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": _SUMMARY})
    assert status == 200, body
    assert _ledger_report_lines(item_id) == [_SUMMARY]

    wl.rebuild_from_projection(CONDUCTOR)

    assert [len(line) for line in _ledger_report_lines(item_id)] == [len(_SUMMARY)]


@pytest.mark.asyncio
async def test_a_savepoint_that_cut_the_line_is_not_resumed(monkeypatch):
    """A savepoint the cutting build wrote must retire to a cold fold."""
    monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 1)
    _real_units(monkeypatch)
    real_version = savepoints.fold_state_version

    with pytest.MonkeyPatch.context() as cutting_build:
        cutting_build.setitem(projection_work._WORK_TEXT_LIMITS, "event", TEXT_LIMIT)
        cutting_build.setattr(
            savepoints,
            "fold_state_version",
            lambda fold: _CUTTING_BUILD_VERSION if fold == "work" else real_version(fold),
        )
        item_id = await _board()
        status, body = await _report(WORKER, {"status": "progress", "summary": _SUMMARY})
        assert status == 200, body
        assert [len(line) for line in _folded_report_lines(item_id)] == [TEXT_LIMIT]
    assert savepoints.slot_checkpoint_path(lg.KIND_SESSION, "u-conductor", "work").is_file()

    projection.forget_slot_folds()  # the restart into this build

    assert [len(line) for line in _folded_report_lines(item_id)] == [len(_SUMMARY)]
