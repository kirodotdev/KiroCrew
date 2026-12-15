"""The root card's "waiting on you" count drops a question the conductor answered.

The card's ``items_question`` counts open items whose worker is waiting on the
conductor's decision (``crew_main_contract.CrewMainDerived.items_question``). A
``decide`` answers the worker's last ``question`` report: the ledger's hand-back rule
(``work_ledger._decided_after_report``) and the Board (``work_ledger_board._is_outstanding``)
both read the item as answered, and the move as the worker's. These tests drive the real
report and record routes into real crew-log units in a temporary home, fold the
conductor's ``work`` board, build the card from it, and count the items the card says
are waiting. They count items, never time.
"""

from __future__ import annotations

import asyncio

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _board, _real_units, _record, _report

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import projection
from kiro_crew.crew_main_contract import build_crew_main
from kiro_crew.dashboard.handlers import work_ledger_board

_isolated = work_ledger_projection_helpers._isolated


def _fold_card() -> dict[str, str]:
    work = projection.read_slot_projection(CONDUCTOR, "work").value
    return dict(build_crew_main({"status": {}, "usage": {}, "approvals": {}, "work": work}))


async def _card() -> dict[str, str]:
    # Off the loop, as the card's own reader runs (``card_lifecycle._read_card_folds``).
    return await asyncio.to_thread(_fold_card)


async def _asked() -> None:
    status, body = await _report(
        WORKER, {"status": "question", "summary": "Option A or option B for the schema?"}
    )
    assert status == 200, body


@pytest.mark.asyncio
async def test_an_answered_question_is_not_waiting_on_you(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    await _asked()
    assert (await _card())["items_question"] == "1 of 1 open items waiting on you"

    status, body = await _record(
        CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "Take option A."}
    )
    assert status == 200, body

    # The ledger and the Board both read the question as answered.
    [item] = wl.list_work_items(CONDUCTOR)
    assert work_ledger_board.work_item_answered(item)
    events = [event.to_dict() for event in wl.read_events(CONDUCTOR, item_id)]
    assert not work_ledger_board._is_outstanding(item, events)

    assert (await _card())["items_question"] == "0 of 1 open items waiting on you"


@pytest.mark.asyncio
async def test_a_new_question_after_the_answer_is_waiting_again(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    await _asked()
    status, body = await _record(
        CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "Take option A."}
    )
    assert status == 200, body
    status, body = await _report(
        WORKER, {"status": "question", "summary": "Option A needs a migration: run it now?"}
    )
    assert status == 200, body

    assert (await _card())["items_question"] == "1 of 1 open items waiting on you"


def _asking(status: str, events: list[dict[str, str]], **stamps: str) -> dict[str, object]:
    report = {"kind": "report", "status": status, "ts": "2026-12-01T10:00:00Z"}
    return {"state": "open", "status": status, "events": [report, *events], **stamps}


@pytest.mark.parametrize(
    ("item", "field", "shown"),
    [
        pytest.param(
            _asking("question", [{"kind": "steer", "ts": "2026-12-01T10:05:00Z"}]),
            "items_question",
            "0 of 1 open items waiting on you",
            id="a-person-steer-answers-it",
        ),
        pytest.param(
            {
                "state": "open",
                "status": "question",
                "events": [],
                "last_report_at": "2026-12-01T10:00:00Z",
                "decided_at": "2026-12-01T10:05:00Z",
            },
            "items_question",
            "0 of 1 open items waiting on you",
            id="report-off-the-tail-decided-after-it",
        ),
        pytest.param(
            _asking("blocked", [{"kind": "decision", "ts": "2026-12-01T10:05:00Z"}]),
            "items_blocked",
            "1 of 1 open items blocked",
            id="blocked-still-counts-its-last-report",
        ),
    ],
)
def test_the_waiting_count_reads_the_fold_item(item, field, shown):
    reads = {"status": {}, "usage": {}, "approvals": {}, "work": {"items": [item], "omitted": 0}}
    assert build_crew_main(reads)[field] == shown  # type: ignore[arg-type]
