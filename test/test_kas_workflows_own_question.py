"""A chat's row keeps its own question apart from a workflow run's wait on a person.

The sidebar's ``needs_input`` folds in a Kiro Agent run that waits on a person
(``kas_slot_needs_person``), so a chat whose own turn runs can read as waiting.
Pause all and the workers panel read ``own_needs_input``, the chat's own question
only: Pause all stops a running chat whose run waits and the panel shows it working.
The terminal chat reads ``needs_input``, so a run that waits on a person ends a
headless run as asked.
"""

from __future__ import annotations

import json

import pytest
from test_crew_pause import _pause_store, _req, _row, _state, routes  # noqa: F401 -- fixtures
from test_kas_slot_needs_person import _FakeRouter

from kiro_crew.cli_chat_headless import asks_now
from kiro_crew.dashboard.handlers.crew_worker_status import _status
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.kas_workflows import router as kas_router


def _member_row(monkeypatch, *, own_question: bool) -> dict:
    """Member ``w1``'s row as the projection gives it: its turn runs, its run waits."""
    run = {"workflowId": "wf1", "slotKey": "w1", "controls": {"needsAttention": True}}
    monkeypatch.setattr(kas_router, "_ROUTER", _FakeRouter([run]), raising=False)
    slot = _ChatSlot("w1")
    slot._question_pending = own_question
    projected = slot.to_dict()
    return _row(
        "w1",
        created_by="root",
        running=True,
        needs_input=projected["needs_input"],
        own_needs_input=projected.get("own_needs_input"),
    )


@pytest.mark.asyncio
async def test_pause_all_stops_a_running_member_whose_run_waits_on_a_person(
    routes, monkeypatch  # noqa: F811 -- the Pause all routes' fixture
):
    # Given: a crew whose member w1 runs a turn while its workflow run waits on a person
    member = _member_row(monkeypatch, own_question=False)
    tree = [_row("root", agent="kirocrew-conductor"), member]

    # When: the person presses Pause all
    resp = await routes.handler.api_crew_pause(_req(_state(tree)))

    # Then: w1's turn is stopped, and its row still reads as needing the person
    assert resp.status == 200 and json.loads(resp.text)["stopped"] == ["w1"]
    assert member["needs_input"] is True


@pytest.mark.parametrize("own_question, status", [(False, "working"), (True, "asking")])
def test_the_workers_panel_shows_a_member_asking_only_for_its_own_question(
    monkeypatch, own_question, status
):
    # Given: member w1's row, its run waiting on a person, with or without its own question
    row = _member_row(monkeypatch, own_question=own_question)

    # When / Then: the panel's status
    assert _status(row) == status


@pytest.mark.parametrize("own_question", [False, True])
def test_the_terminal_chat_reports_a_question_for_a_runs_wait_too(monkeypatch, own_question):
    # Given: member w1's row, its run waiting on a person, with or without its own question
    row = _member_row(monkeypatch, own_question=own_question)

    # When / Then: the terminal chat reports one question, since the run cannot end unanswered
    assert [e["kind"] for e in asks_now({"w1": row}, {"w1"}, [], "", False)] == ["question"]
