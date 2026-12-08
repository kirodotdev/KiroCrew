"""The ``work`` fold keeps a worker's report line whole up to the store's own bound.

A report's event line is its summary, which the store keeps up to 500 characters
(``MAX_EVENT_TEXT_CHARS``), and the fold declares the same bound
(``WORK_EVENT_TEXT_LIMIT``). The work ledger's files are a cache of the crew log:
``rebuild_from_projection`` rewrites every item's event log from this fold. These
tests drive the real report route, the real crew-log units and the real rebuild in a
temporary home, then count the characters of each event line that comes back.
They count characters, never time, so they run the same on Windows.
"""

from __future__ import annotations

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _board, _real_units, _report

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import projection
from kiro_crew.crew_log.projection_values import TEXT_LIMIT

_isolated = work_ledger_projection_helpers._isolated

#: A summary a worker may write: longer than the shared label width, inside the store's bound.
_SUMMARY = (
    "Root cause found: the retry loop re-reads the token on every attempt, so the 401 "
    "from the expired session is retried five times before the refresh runs. Fixed in "
    "auth/retry.py by refreshing before the second attempt; added test_refresh_first. "
    "Tests: pytest test/test_auth_retry.py -q -> 14 passed. Remaining risk: the CLI "
    "path still calls the old helper; I left it unchanged and noted it in the PR body "
    "so the reviewer can decide. Next: wait for CI on the PR, then report done."
)


def _report_lines(item_id: str) -> list[str]:
    return [e.text for e in wl.read_events(CONDUCTOR, item_id) if e.kind == "report"]


@pytest.mark.asyncio
async def test_a_rebuild_keeps_a_report_line_the_store_kept(monkeypatch):
    assert TEXT_LIMIT < len(_SUMMARY) <= wl.MAX_EVENT_TEXT_CHARS
    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": _SUMMARY})
    assert status == 200, body
    assert _report_lines(item_id) == [_SUMMARY]

    wl.rebuild_from_projection(CONDUCTOR)

    assert [len(text) for text in _report_lines(item_id)] == [len(_SUMMARY)]
    assert _report_lines(item_id) == [_SUMMARY]


@pytest.mark.asyncio
async def test_the_work_fold_serves_the_whole_report_line(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": _SUMMARY})
    assert status == 200, body
    folded = projection.read_slot_projection(CONDUCTOR, "work").value
    [item] = [row for row in folded["items"] if row["item_id"] == item_id]
    lines = [event["text"] for event in item["events"] if event["kind"] == "report"]
    assert lines == [_SUMMARY]
    # The item's summary field already comes back whole; only the event line is cut.
    assert item["summary"] == _SUMMARY
