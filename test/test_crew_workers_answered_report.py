"""The Crew list stops filing a worker under its conductor once its report is answered.

A ``blocked`` / ``question`` report puts the worker in ``with_conductor`` ("Waiting on
the main chat"). The conductor's ``decide``, or the person's steer after the report,
hands the next move back to the worker, as the Board (``answered_since_report``) and
the stale rule read it, and so does a ``done`` the conductor ruled ``fail``. These cases
read the real work-ledger store through
``crew_workers._ledger_items``; nothing waits on a clock.
"""

from __future__ import annotations

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

from kiro_crew import session_ledger
from kiro_crew import work_ledger as wl

_isolated_home = work_ledger_helpers._isolated_home


def _asking_item(status: str) -> str:
    item_id = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER)
    wl.apply_worker_report(CONDUCTOR, item_id, status=status, summary="which branch?")
    return item_id


def _progress() -> str:
    from kiro_crew.dashboard.handlers import crew_workers

    return crew_workers._ledger_items(CONDUCTOR)[session_ledger.ledger_key(WORKER)].progress


@pytest.mark.parametrize("status", ["question", "blocked"])
def test_an_unanswered_report_waits_on_the_conductor(status):
    _asking_item(status)
    assert _progress() == "with_conductor"


@pytest.mark.parametrize("status", ["question", "blocked"])
def test_a_report_the_conductor_answered_is_the_workers_move(status):
    item_id = _asking_item(status)
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="use main")
    assert _progress() == ""


def test_a_question_the_person_answered_with_a_steer_is_the_workers_move():
    item_id = _asking_item("question")
    assert wl.apply_person_steer(CONDUCTOR, item_id, "use main") is not None
    assert _progress() == ""


def test_a_new_question_after_the_answer_waits_on_the_conductor_again():
    item_id = _asking_item("question")
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="use main")
    # Possibly in the same second as the decide: the tail's order decides either way.
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="and the tag?")
    assert _progress() == "with_conductor"


@pytest.mark.parametrize(("decided", "progress"), [(True, ""), (False, "with_conductor")])
def test_an_unreadable_tail_leaves_the_items_own_stamps_to_decide(monkeypatch, decided, progress):
    from kiro_crew.dashboard.handlers import work_ledger_board

    item_id = _asking_item("question")
    if decided:
        wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="use main")

    def _unreadable(*_a, **_k):
        raise OSError("tail unreadable")

    monkeypatch.setattr(work_ledger_board, "_tail_events", _unreadable)
    assert _progress() == progress


def test_an_answered_report_groups_as_an_idle_worker():
    from kiro_crew.dashboard.handlers import crew_workers

    item = wl.read_work_item(CONDUCTOR, _asking_item("question"))
    assert crew_workers._group("idle", crew_workers._progress_of(item, True)) == "waiting"
    assert crew_workers._group("idle", crew_workers._progress_of(item)) == "with_conductor"


@pytest.mark.parametrize(("verdict", "progress"), [("fail", ""), ("pending", "done")])
def test_a_done_the_conductor_ruled_fail_is_the_workers_move(verdict, progress):
    item_id = _asking_item("done")
    counted = {"fails": 1} if verdict == "fail" else {}
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict=verdict, **counted)
    assert _progress() == progress
