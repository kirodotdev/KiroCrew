"""A new worker's first wait wakes its conductor, even when the worker before it said the same.

``ledger_wake.repeats_wait`` keeps a ``blocked`` (or an identical ``question``) that
repeats the WORKER's previous report from waking the conductor again, across the
conductor's own writes. After a release and a new ``bind``, the new worker's first
``blocked`` is news. These tests drive the real store and the real ``WorkLedgerProbe``.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import work_ledger

CONDUCTOR = "chat-conductor"
FIRST_WORKER = "chat-worker-one"
SECOND_WORKER = "chat-worker-two"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


@pytest.fixture
def clock(monkeypatch):
    """The store's stamp clock, so two reports never share a second (and an id)."""
    from kiro_crew import work_ledger_records
    from kiro_crew.testing.clock import ManualClock

    manual = ManualClock()
    manual.install(monkeypatch, work_ledger_records, time=False, datetime=True)
    return manual


class _Job:
    id = "loop-1"


class _Ctx:
    def __init__(self) -> None:
        self.message = json.dumps({"conductor": CONDUCTOR})
        self.job = _Job()


def _wakes(item_id: str) -> list[str]:
    """The report wakes one patrol tick names for *item_id* (stalls left out)."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    probe = WorkLedgerProbe()
    ctx = _Ctx()
    probe.identity(ctx)
    tick = probe.observe(ctx)
    return [o.brief for o in tick.observations if f"item={item_id} status=" in o.brief]


def _item_bound_to_first_worker() -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="ship the port")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="port the gate", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=FIRST_WORKER
    )
    return item_id


def _rebind(item_id: str, clock, old: str, new: str) -> None:
    """The *old* worker's chat is deleted (release), and the conductor binds *new*."""
    clock.advance(60)
    work_ledger.apply_local_release(CONDUCTOR, item_id, worker_session_key=old)
    clock.advance(60)
    work_ledger.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=new)


@pytest.mark.parametrize("reason", [None, "needs_human"])
def test_each_replacement_workers_first_blocked_wakes_the_conductor(clock, reason):
    """A worker replaced twice: each new worker's first wait wakes, its repeat does not."""
    item_id = _item_bound_to_first_worker()
    woke = [f"[work-ledger wake] item={item_id} status=blocked"]

    def report(summary: str) -> list[str]:
        clock.advance(600)
        work_ledger.apply_worker_report(
            CONDUCTOR, item_id, status="blocked", summary=summary, reason=reason
        )
        return _wakes(item_id)

    assert report("no push rights") == woke, "the first worker's blocked wakes"
    _rebind(item_id, clock, FIRST_WORKER, SECOND_WORKER)
    assert _wakes(item_id) == []
    assert report("CI is red on main") == woke, "the second worker's first report is news"
    _rebind(item_id, clock, SECOND_WORKER, "chat-worker-three")
    assert report("CI is red on main") == woke, "the third worker's first report is news"
    assert report("still red") == [], "the third worker repeating its own wait"


def test_a_new_workers_first_question_wakes_even_when_worded_like_the_old_one(clock):
    item_id = _item_bound_to_first_worker()
    work_ledger.apply_worker_report(
        CONDUCTOR, item_id, status="question", summary="Which branch do I target?"
    )
    assert len(_wakes(item_id)) == 1
    _rebind(item_id, clock, FIRST_WORKER, SECOND_WORKER)
    clock.advance(600)
    work_ledger.apply_worker_report(
        CONDUCTOR, item_id, status="question", summary="Which branch do I target?"
    )
    assert len(_wakes(item_id)) == 1, "the new worker asked; nobody has answered it"


def test_the_same_worker_repeating_its_wait_across_a_decide_still_stays_quiet(clock):
    """The deliberate rule is kept: one worker saying the same wait again is no news."""
    item_id = _item_bound_to_first_worker()
    work_ledger.apply_worker_report(
        CONDUCTOR, item_id, status="blocked", summary="no push rights", reason="needs_human"
    )
    assert len(_wakes(item_id)) == 1
    clock.advance(60)
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="wait")
    clock.advance(60)
    work_ledger.apply_worker_report(
        CONDUCTOR, item_id, status="blocked", summary="still no rights", reason="needs_human"
    )
    assert _wakes(item_id) == [], "the same worker's repeat across a decide"
