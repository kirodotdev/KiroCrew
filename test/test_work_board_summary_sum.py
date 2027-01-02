"""The sum the ``work_ledger_read`` text states over a summary's counts is the one it computes.

``work_board_summary.build`` puts every open row in exactly one of three places: working
(a worker holds the next move), starting (its session start is queued, no worker yet)
or listed as needing the conductor. ``open_unbound`` counts the listed rows with no
worker, a part of ``open_needs_you``, not beside it. So an unfiltered read balances as
``closed + open_working + open_starting + open_needs_you = on_board``; these tests build
boards holding every kind of row and hold the text to that sum.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import fabric_texts_on, work_board_summary

#: The sum the tool text states, read against :func:`work_board_summary.build`.
SUM = "closed + open working + open starting + open needing you = on_board"
_TERMS = ("closed", "open_working", "open_starting", "open_needs_you")


def _row(item_id: str, state: str = "open", **fields: Any) -> dict[str, Any]:
    return {"item_id": item_id, "state": state, **fields}


def _reconcile(rows: list[dict[str, Any]], starting: frozenset[str]) -> dict[str, Any]:
    return work_board_summary.build(rows, {}, starting=starting)["reconcile"]


def test_every_kind_of_row_is_counted_once_by_the_stated_sum() -> None:
    rows = [
        _row("it_accepted", "accepted"),
        _row("it_rejected", "rejected"),
        _row("it_abandoned", "abandoned"),
        _row("it_working", worker_session_key="w-1", status="progress"),
        _row("it_starting"),
        _row("it_question", worker_session_key="w-2", status="question"),
        _row("it_unbound"),
    ]
    reconcile = _reconcile(rows, frozenset({"it_starting"}))
    assert {term: reconcile[term] for term in _TERMS} == {
        "closed": 3,
        "open_working": 1,
        "open_starting": 1,
        "open_needs_you": 2,
    }
    assert sum(reconcile[term] for term in _TERMS) == reconcile["on_board"] == len(rows)
    # Unbound is one of the listed reasons: adding it again would count a row twice.
    assert reconcile["open_unbound"] == 1 <= reconcile["open_needs_you"]


def test_a_board_of_only_unbound_and_starting_rows_balances_by_the_same_sum() -> None:
    rows = [_row("it_unbound_1"), _row("it_unbound_2"), _row("it_starting")]
    reconcile = _reconcile(rows, frozenset({"it_starting"}))
    assert (reconcile["open_starting"], reconcile["open_needs_you"]) == (1, 2)
    assert reconcile["open_unbound"] == 2
    assert sum(reconcile[term] for term in _TERMS) == reconcile["on_board"] == 3


def test_a_queued_item_whose_acceptance_is_not_concrete_yet_counts_as_starting() -> None:
    rows = [_row("it_starting", acceptance_concrete=False)]
    built = work_board_summary.build(rows, {}, starting=frozenset({"it_starting"}))
    assert (built["reconcile"]["open_starting"], built["reconcile"]["open_needs_you"]) == (1, 0)
    assert built["counts"]["flags"]["not_concrete"] == 1  # the warning is still counted


def test_the_tool_text_states_that_sum_and_no_other() -> None:
    text = fabric_texts_on.ON_TEXTS["desc:work_ledger_read"]
    assert f"({SUM}, unfiltered;" in text
    assert "open unbound =" not in text
    rule = fabric_texts_on.ON_TEXTS["act_by_status"]
    assert "reconciles it (closed + open working, starting or needing you)" in rule
