"""The work-ledger watch's quiet-floor code check: facts in, verdict out.

:func:`decide` is pure, so each wake reason is pinned on hand-built facts. A few
tests run :func:`~kiro_crew.probes.work_ledger.floor_facts` against a real ledger in a private data home, so the facts
the gate hands :func:`decide` are the ones the board shows.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest

from kiro_crew import ledger_wake, work_ledger
from kiro_crew.probes import ledger_floor_check as check
from kiro_crew.probes import work_ledger as ledger_probe

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"
_ITEM_BUDGET_SECS = 3600.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def _item(*, budget_secs: float | None = _ITEM_BUDGET_SECS, **overrides) -> check.ItemFacts:
    """A ``progress`` item inside its budget whose worker is running: all clear."""
    values = dict(
        item_id="it_1",
        status="progress",
        verdict=None,
        worker_owns_move=True,
        stale=False,
        orphaned=False,
        pending_overdue=False,
        report_undelivered=False,
        budget_secs=budget_secs,
        elapsed_secs=600.0,
        worker_running=True,
        worker_closed=False,
        worker_looping=False,
        worker_loop_held=False,
        worker_loop_failing=False,
    )
    values.update(overrides)
    return check.ItemFacts(**values)


def _done(**overrides) -> check.ItemFacts:
    """A ``done`` / ``pending`` item whose worker holds a loop that can fire."""
    values = dict(
        status="done",
        verdict="pending",
        worker_owns_move=False,
        worker_running=False,
        worker_looping=True,
    )
    values.update(overrides)
    return _item(**values)


def _facts(*items: check.ItemFacts, **overrides) -> check.FloorFacts:
    values = dict(conductor=CONDUCTOR, ledger_idle=True, items=tuple(items))
    values.update(overrides)
    return check.FloorFacts(**values)


def test_all_clear_is_quiet():
    verdict = check.decide(_facts(_item(), _done(item_id="it_2")))
    assert verdict.wake is False
    assert "all clear" in verdict.reason


@pytest.mark.parametrize(
    "item, reason",
    [
        (_item(stale=True), "stale"),
        (_item(orphaned=True), "orphaned"),
        (_done(pending_overdue=True), "pending_overdue"),
        (_item(report_undelivered=True), "report_undelivered"),
        (_item(elapsed_secs=3600.0), "past its budget"),
        (_item(budget_secs=None), "no budget recorded"),
        (_item(elapsed_secs=None), "age unreadable"),
        (_item(worker_closed=True), "worker session closed"),
        (_item(worker_running=False), "worker neither running nor looping"),
        (_item(worker_loop_failing=True), "worker loop failing"),
        (_done(worker_closed=True), "done, worker session closed"),
        (_done(worker_looping=False), "done, worker holds no loop that can fire"),
        (_done(worker_loop_held=True), "done, worker holds no loop that can fire"),
        (_done(worker_loop_failing=True), "done, worker loop failing"),
    ],
)
def test_each_wake_reason_wakes(item, reason):
    verdict = check.decide(_facts(_done(item_id="it_0"), item))
    assert verdict.wake is True
    assert verdict.reason == f"{item.item_id}: {reason}"


def test_a_worker_report_since_the_last_turn_wakes():
    assert check.decide(_facts(_item(), ledger_idle=False)).wake is True


def test_an_empty_board_wakes():
    assert check.decide(_facts()).wake is True


def test_a_waiting_item_is_the_conductors_move_and_stays_quiet():
    # A ``blocked`` report already woke the conductor; only staleness matters here.
    item = _item(status="blocked", worker_owns_move=False, worker_running=False, budget_secs=None)
    assert check.decide(_facts(item)).wake is False


@pytest.mark.parametrize("facts", [None, {}, "facts", _facts(_item(), error="no readable ledger")])
def test_missing_or_incomplete_facts_wake(facts):
    assert check.decide(facts).wake is True


def test_a_defect_in_the_check_wakes(monkeypatch):
    def broken(_facts):
        raise RuntimeError("bug")

    monkeypatch.setattr(check, "_decide", broken)
    verdict = check.decide(_facts(_item()))
    assert verdict.wake is True and "RuntimeError" in verdict.reason


def test_a_non_boolean_flag_wakes():
    # A flag that is not a real ``False`` is doubt, and doubt spends the turn.
    assert check.decide(_facts(_item(stale=None))).wake is True


def test_the_facts_are_plain_json_data():
    """A later source of the same verdict reads this shape; it must round-trip."""
    facts = _facts(_item(), _done(item_id="it_2"))
    assert json.loads(json.dumps(dataclasses.asdict(facts)))["items"][1]["status"] == "done"


@pytest.mark.parametrize(
    "decision, secs",
    [("budget: 45m. ship it", 2700.0), ("Budget:120m", 7200.0), ("no line", None), ("", None)],
)
def test_budget_is_read_from_the_decision(decision, secs):
    assert check.budget_secs(decision) == secs


# -- floor_facts, against a real ledger ------------------------------------------


def _resolvers(**answers):
    keys = ("running", "closed", "looping", "held", "failing")
    return {key: (lambda _k, v=answers.get(key, False): v) for key in keys}


def _board(*, decision: str = "budget: 60m", status: str = "progress") -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="ship")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="do it", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER
    )
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision=decision)
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status=status, summary="on it")
    return item_id


def test_floor_facts_reads_the_board_into_facts():
    item_id = _board()
    facts = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, **_resolvers(running=True))
    assert facts.error == ""
    (item,) = facts.items
    assert item.item_id == item_id and item.budget_secs == 3600.0
    assert item.worker_owns_move and item.worker_running and not item.stale
    assert check.decide(facts).wake is False


def test_floor_facts_sees_a_done_items_worker_loop_end():
    _board(status="done")
    looping = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, **_resolvers(looping=True))
    gone = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, **_resolvers(looping=False))
    assert check.decide(looping).wake is False
    assert check.decide(gone).reason.endswith("done, worker holds no loop that can fire")


def test_floor_facts_sees_a_budget_run_out():
    _board(decision="budget: 30m")
    later = datetime.now(timezone.utc) + timedelta(minutes=31)
    facts = ledger_probe.floor_facts(
        CONDUCTOR, ledger_idle=True, now=later, **_resolvers(running=True)
    )
    assert check.decide(facts).reason.endswith("past its budget")


def test_floor_facts_leave_a_held_blocked_item_to_the_conductor():
    """A ``[hold] `` decide keeps the next move with the conductor, so an idle worker
    with no budget line spends no floor turn. A closed worker still does."""
    work_ledger.ensure_conductor(CONDUCTOR, goal="ship")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="do it", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER
    )
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="blocked", summary="waits")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "decide", item_id=item_id, decision="[hold] waits for it_2 to merge"
    )
    later = datetime.now(timezone.utc) + timedelta(hours=3)
    idle = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, now=later, **_resolvers())
    assert [item.worker_owns_move for item in idle.items] == [False]
    assert check.decide(idle) == check.FloorVerdict(False, "all clear (1 open)")
    resolvers = _resolvers()
    resolvers["closed"] = lambda key: key != CONDUCTOR
    gone = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, now=later, **resolvers)
    assert check.decide(gone) == check.FloorVerdict(True, f"{item_id}: stale")


def test_floor_facts_with_no_ledger_is_an_error():
    facts = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, **_resolvers())
    assert facts.error and check.decide(facts).wake is True


def test_floor_facts_turns_a_resolver_fault_into_an_error():
    _board()

    def raises(_key):
        raise OSError("slot table gone")

    resolvers = _resolvers(running=True)
    resolvers["closed"] = raises
    facts = ledger_probe.floor_facts(CONDUCTOR, ledger_idle=True, **resolvers)
    assert "OSError" in facts.error and check.decide(facts).wake is True


class _Loop:
    def __init__(self, failed: int = 0, active: bool = True) -> None:
        self.active = active
        self.consecutive_failed_cycles = failed
        self.consecutive_start_failures = 0


class _Service:
    def __init__(self, loop) -> None:
        self._loop = loop

    def get_by_slot(self, key):
        return self._loop if key == WORKER else None


def test_worker_loop_failing_reads_the_loop_table():
    assert ledger_wake.worker_loop_failing(_Service(_Loop(failed=1)), WORKER) is True
    assert ledger_wake.worker_loop_failing(_Service(_Loop()), WORKER) is False
    assert ledger_wake.worker_loop_failing(_Service(_Loop(failed=2, active=False)), WORKER) is False
    assert ledger_wake.worker_loop_failing(object(), WORKER) is True, "unreadable is doubt"
