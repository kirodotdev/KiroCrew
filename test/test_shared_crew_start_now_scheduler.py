"""``FairScheduler.force_admit``: Start now's slot above the limits, its cap and its charge-back."""

from __future__ import annotations

import pytest

from kiro_crew.shared_crew import scheduler as sch
from kiro_crew.shared_crew.admission import ReasonCode
from kiro_crew.shared_crew.scheduler import Decision, FairScheduler, SchedulerLimits, Ticket
from kiro_crew.testing.clock import ManualClock

A, B, C = "p_alice", "p_bob", "p_carol"
WorkClass = sch.WorkClass


def _limits(**kw: int) -> SchedulerLimits:
    base = dict(principal_active=1, principal_children=3, principal_queue=8, crew_active=8)
    return SchedulerLimits(**{**base, "crew_children": 6, "crew_queue": 20, **kw})


def _t(work_id: str, who: str, cls: WorkClass = WorkClass.ROOT) -> Ticket:
    return Ticket(work_id=work_id, budget_key=who, session_key="s-" + work_id, work_class=cls)


def test_the_host_wide_cap_is_two_turns():
    assert sch.START_NOW_EXTRA_MAX == 2


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(start=5_000.0)


def _full(s: FairScheduler, who: str, n: int, prefix: str) -> None:
    for i in range(n):
        s.submit(_t(f"{prefix}{i}", who))


def test_it_admits_a_queued_root_over_the_person_s_limit(clock):
    s = FairScheduler(_limits(), clock=clock.time)
    _full(s, A, 1, "run")
    assert s.submit(_t("q", A)).decision is Decision.QUEUED
    result = s.force_admit("q")
    assert (result.decision, result.forced, result.in_use) == (Decision.ADMITTED, True, 1)
    assert result.over == ("principal",)
    assert s.is_active("q") and not s.is_queued("q")
    principal, _crew = s.usage(A)
    assert principal.active == 2 and principal.active_limit == 1


def test_it_admits_over_the_crew_limit_and_names_both_scopes(clock):
    s = FairScheduler(_limits(principal_active=1, crew_active=2), clock=clock.time)
    s.submit(_t("a0", A))
    s.submit(_t("b0", B))
    assert s.submit(_t("c0", C)).decision is Decision.QUEUED
    assert s.force_admit("c0").over == ("crew",)
    s.submit(_t("a1", A))
    assert s.force_admit("a1").over == ("principal", "crew")
    assert s.snapshot()["crew_root_active"] == 4


@pytest.mark.parametrize("kind", ["parked", "child", "unknown"])
def test_it_refuses_what_is_not_a_queued_root(clock, kind):
    s = FairScheduler(_limits(principal_children=1), clock=clock.time)
    _full(s, A, 1, "run")
    if kind == "parked":
        s.park(_t("x", A))
    elif kind == "child":
        # The scheduler never queues a child: place one by hand to reach the guard.
        s._queued["x"] = _t("x", A, WorkClass.CHILD)
    result = s.force_admit("x")
    assert (result.decision, result.reason) == (Decision.REJECTED, ReasonCode.NOT_QUEUED)
    assert s.forced_in_use() == 0


def test_a_third_forced_ticket_waits_while_two_hold_slots(clock):
    s = FairScheduler(_limits(), clock=clock.time)
    _full(s, A, 4, "w")
    assert s.force_admit("w1").forced
    assert s.force_admit("w2").forced
    third = s.force_admit("w3")
    assert (third.decision, third.reason) == (Decision.REJECTED, ReasonCode.START_NOW_LIMIT)
    assert third.in_use == 2 and s.is_queued("w3")
    s.release("w1")
    assert s.force_admit("w3").forced


def test_a_ticket_already_holding_a_slot_answers_admitted_without_forcing(clock):
    s = FairScheduler(_limits(), clock=clock.time)
    s.submit(_t("w0", A))
    result = s.force_admit("w0")
    assert result.decision is Decision.ADMITTED and not result.forced
    s.submit(_t("q", A))
    assert s.force_admit("q").forced
    again = s.force_admit("q")
    assert again.decision is Decision.ADMITTED and not again.forced
    assert s.forced_in_use() == 1


def test_one_release_after_a_forced_start_admits_nothing_and_the_next_admits_the_head(clock):
    s = FairScheduler(_limits(principal_active=2), clock=clock.time)
    s.submit(_t("t1", A))
    s.submit(_t("t2", A))
    s.submit(_t("forced", A))
    s.submit(_t("next", A))
    s.force_admit("forced")
    assert s.release("t1").admitted == ()
    assert s.is_queued("next")
    assert [t.work_id for t in s.release("t2").admitted] == ["next"]


def test_the_crew_scope_is_charged_back_too(clock):
    s = FairScheduler(_limits(principal_active=4, crew_active=2), clock=clock.time)
    s.submit(_t("a0", A))
    s.submit(_t("b0", B))
    s.submit(_t("c0", C))
    s.submit(_t("b1", B))
    s.force_admit("c0")
    assert s.release("a0").admitted == ()
    assert [t.work_id for t in s.release("b0").admitted] == ["b1"]


def _admission_order(s: FairScheduler, holders: list[str]) -> list[str]:
    order: list[str] = []
    for holder in holders:
        order += [t.work_id for t in s.release(holder).admitted]
    return order


def _drr_setup(clock, *, force: bool) -> list[str]:
    s = FairScheduler(_limits(principal_active=4, crew_active=1), clock=clock.time)
    s.submit(_t("hold0", C))
    for i in range(3):
        s.submit(_t(f"a{i}", A))
        s.submit(_t(f"b{i}", B))
    s.submit(_t("c-urgent", C))
    if force:
        assert s.force_admit("c-urgent").forced
        holders = ["hold0", "c-urgent"]
    else:
        assert s.cancel_queued("c-urgent") is not None
        holders = ["hold0"]
    order = _admission_order(s, holders)
    while s.active_tickets():
        order += _admission_order(s, [t.work_id for t in s.active_tickets()])
    return order


def test_a_forced_start_leaves_every_other_person_s_drr_order_unchanged(clock):
    assert _drr_setup(clock, force=True) == _drr_setup(clock, force=False)


def test_a_held_ticket_marked_forced_counts_toward_the_cap(clock):
    s = FairScheduler(_limits(), clock=clock.time)
    held = _t("held", A)
    held.forced = True
    s.hold(held)
    assert s.forced_in_use() == 1


def test_apps_hold_one_forced_slot_while_the_owner_still_gets_the_other(clock):
    s = FairScheduler(_limits(principal_active=1, crew_active=8), clock=clock.time)
    _full(s, A, 1, "run")
    for name in ("app1", "app2", "owner"):
        s.submit(_t(name, A))
    assert s.force_admit("app1", by_app=True).forced
    refused = s.force_admit("app2", by_app=True)
    assert (refused.decision, refused.reason) == (Decision.REJECTED, ReasonCode.START_NOW_LIMIT)
    assert s.is_queued("app2")
    assert s.force_admit("owner").forced
    s.release("app1")
    assert s.force_admit("app2", by_app=True).forced


@pytest.mark.parametrize(
    ("extra", "forced", "by_app"),
    [
        ({"forced": True, "forced_by": "app"}, True, True),
        ({"forced": True, "forced_by": "dashboard"}, True, False),
        ({"forced": True}, True, False),
        ({"forced_by": "app"}, False, False),
    ],
)
def test_a_restored_ticket_counts_toward_the_share_it_was_forced_under(
    clock, extra, forced, by_app
):
    s = FairScheduler(_limits(), clock=clock.time)
    held = _t("held", A)
    held.restore_forced(extra)
    s.hold(held)
    assert (s.forced_in_use(), s.forced_in_use(by_app=True)) == (int(forced), int(by_app))
