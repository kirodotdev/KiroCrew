"""``ctx.chat_slots.nudges().update``: an app pauses and revives its own loop (seam level 37).

A former built-in pauses its worker's AutoNudge loop while a verdict waits for the
running turn, marks the pause with that verdict before it commits it, and revives a loop
paused by hand or stopped when the app was switched off. The seam reaches only the app's
own loops on its own live slots, stores an app's marker under its own name, revives only
the two pauses that leave nothing finished, never as a fresh run, and writes through the
chokepoint the route uses. These run the real service and the real chokepoint; the SEL
writer and the app-isolation denial writer are recorded.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from autonudge_helpers import _enable  # noqa: F401
from autonudge_helpers import svc_fixture  # noqa: F401

from kiro_crew import autonudge_authz
from kiro_crew.apps import chat_slot_nudge_update as update_mod
from kiro_crew.apps.app_loops import APP_DISABLED_REASON
from kiro_crew.apps.chat_slot_sdk import AppNudges, ChatSlotRefused, ChatSlotSDK
from kiro_crew.autonudge import (
    AUTONUDGE_STOP_REASON,
    CONSECUTIVE_FAILURE_REASON,
    CYCLE_CAP_REASON,
    MANUAL_STOP_REASON,
    RUNTIME_BUDGET_REASON,
)
from kiro_crew.monitoring.models import MonitorBudgets

APP = "slot-probe"
OTHER = "slot-other"
KEY = f"{APP}-crew-1"
OTHER_KEY = f"{OTHER}-crew-1"
#: A cadence no case waits out, so no timer fires while a case runs.
_IDLE_SECS = 3600
#: Lost-run ceiling for an await the case itself must complete; a hang guard, never a
#: performance assertion.
_LOST_RUN_SECS = 30.0


class _State(SimpleNamespace):
    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)


def _slot(key: str = KEY, app: str = APP) -> SimpleNamespace:
    return SimpleNamespace(key=key, _app=app, mode="", is_closing=False)


@pytest.fixture
def audit(monkeypatch):
    """The chokepoint's SEL rows and the seam's app-isolation denial rows, recorded."""
    rows: list[dict[str, Any]] = []
    denials: list[tuple[str, str, str, str]] = []
    monkeypatch.setattr(
        autonudge_authz,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: rows.append(kw)),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.audit_app_slot_denial",
        lambda app, operation, key, reason: denials.append((app, operation, key, reason)),
    )
    return SimpleNamespace(rows=rows, denials=denials)


async def _world(svc: Any, audit: SimpleNamespace) -> SimpleNamespace:
    """A started service with one loop on the app's live slot and one on another app's."""
    state = _State(_slots={KEY: _slot(), OTHER_KEY: _slot(OTHER_KEY, OTHER)})
    await svc.start()
    own = await svc.add(slot_key=KEY, message="next cycle", idle_secs=_IDLE_SECS, max_cycles=3)
    other = await svc.add(slot_key=OTHER_KEY, message="theirs", idle_secs=_IDLE_SECS)
    nudges = AppNudges(ChatSlotSDK(APP), svc, state)
    return SimpleNamespace(svc=svc, state=state, own=own, other=other, nudges=nudges, audit=audit)


async def _bounded(coro: Any) -> Any:
    return await asyncio.wait_for(coro, _LOST_RUN_SECS)


def _stop(world: SimpleNamespace, reason: str) -> None:
    """Leave the app's loop stopped with *reason*, as the service or the host left it."""
    loop = world.svc.get_by_id(world.own.id)
    loop.active = False
    loop.stopped_reason = reason


# ── a pause ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_plain_pause_stops_the_loop_as_manual_through_the_audited_chokepoint(svc, audit):
    world = await _world(svc, audit)
    loop = await _bounded(world.nudges.update(world.own.id, active=False))
    assert loop is not None and loop.active is False
    assert loop.stopped_reason == MANUAL_STOP_REASON
    invoked = [row for row in world.audit.rows if row["outcome"] == "invoked"]
    assert len(invoked) == 1 and invoked[0]["source"] == f"app:{APP}"
    assert invoked[0]["critical"] is True
    assert world.audit.denials == []


@pytest.mark.asyncio
async def test_a_marked_pause_is_stored_under_the_apps_own_name(svc, audit):
    world = await _world(svc, audit)
    loop = await _bounded(
        world.nudges.update(world.own.id, active=False, stopped_reason="campaign_complete")
    )
    assert loop is not None and loop.active is False
    assert loop.stopped_reason == f"app:{APP}:campaign_complete"
    assert loop.stopped_reason == update_mod.stored_marker(APP, "campaign_complete")


@pytest.mark.asyncio
async def test_a_marked_pause_of_a_loop_that_already_stopped_changes_nothing(svc, audit):
    world = await _world(svc, audit)
    _stop(world, CYCLE_CAP_REASON)
    assert (
        await _bounded(world.nudges.update(world.own.id, active=False, stopped_reason="done"))
        is None
    )
    assert world.svc.get_by_id(world.own.id).stopped_reason == CYCLE_CAP_REASON
    assert world.audit.rows == [], "nothing was written, so nothing was audited"


@pytest.mark.asyncio
async def test_an_unmarked_pause_of_a_stopped_loop_writes_nothing(svc, audit):
    world = await _world(svc, audit)
    _stop(world, MANUAL_STOP_REASON)
    assert await _bounded(world.nudges.update(world.own.id, active=False)) is None
    assert world.svc.get_by_id(world.own.id).stopped_reason == MANUAL_STOP_REASON
    assert world.audit.rows == [] and world.audit.denials == []


@pytest.mark.asyncio
async def test_a_later_unmarked_pause_keeps_the_apps_marker(svc, audit):
    """The verdict an app marked survives its own reconciler pausing the loop again."""
    world = await _world(svc, audit)
    marked = update_mod.stored_marker(APP, "campaign_complete")
    await _bounded(
        world.nudges.update(world.own.id, active=False, stopped_reason="campaign_complete")
    )
    rows = len(world.audit.rows)
    assert await _bounded(world.nudges.update(world.own.id, active=False)) is None
    assert world.svc.get_by_id(world.own.id).stopped_reason == marked
    assert len(world.audit.rows) == rows, "the second pause wrote nothing"
    assert await _bounded(world.nudges.update(world.own.id, active=True)) is None
    assert world.svc.get_by_id(world.own.id).active is False, "the marked loop is never revived"


@pytest.mark.parametrize("reason", [None, APP_DISABLED_REASON, CYCLE_CAP_REASON])
@pytest.mark.asyncio
async def test_any_later_stop_through_the_service_keeps_the_apps_marker(svc, audit, reason):
    """The route's pause, the app-disable stop and a bound all reach ``svc.update``."""
    world = await _world(svc, audit)
    marked = update_mod.stored_marker(APP, "campaign_complete")
    await _bounded(
        world.nudges.update(world.own.id, active=False, stopped_reason="campaign_complete")
    )
    await _bounded(world.svc.update(world.own.id, active=False, stopped_reason=reason))
    loop = world.svc.get_by_id(world.own.id)
    assert loop.active is False and loop.stopped_reason == marked


# ── a revival ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("reason", [MANUAL_STOP_REASON, APP_DISABLED_REASON])
@pytest.mark.asyncio
async def test_a_plain_or_app_disable_pause_on_the_apps_live_slot_is_revived(svc, audit, reason):
    world = await _world(svc, audit)
    _stop(world, reason)
    loop = await _bounded(world.nudges.update(world.own.id, active=True))
    assert loop is not None and loop.active is True
    assert loop.stopped_reason == ""
    assert world.audit.denials == []


@pytest.mark.asyncio
async def test_a_revival_is_never_a_fresh_run(svc, audit):
    """A spent cap stays spent: the person's Resume resets it, an app's revival does not."""
    world = await _world(svc, audit)
    loop = world.svc.get_by_id(world.own.id)
    loop.cycle_count = 3
    _stop(world, MANUAL_STOP_REASON)
    revived = await _bounded(world.nudges.update(world.own.id, active=True))
    assert revived is not None and revived.cycle_count == 3


@pytest.mark.parametrize(
    "reason",
    [
        CYCLE_CAP_REASON,
        RUNTIME_BUDGET_REASON,
        CONSECUTIVE_FAILURE_REASON,
        AUTONUDGE_STOP_REASON,
        f"app:{APP}:campaign_complete",
    ],
)
@pytest.mark.asyncio
async def test_a_loop_stopped_for_any_other_reason_stays_stopped(svc, audit, reason):
    world = await _world(svc, audit)
    _stop(world, reason)
    assert await _bounded(world.nudges.update(world.own.id, active=True)) is None
    loop = world.svc.get_by_id(world.own.id)
    assert loop.active is False and loop.stopped_reason == reason
    assert world.audit.denials == [(APP, "autonudge_update", KEY, update_mod.NOT_REVIVABLE_DENIED)]
    assert world.audit.rows == []


@pytest.mark.asyncio
async def test_the_revival_is_retaken_under_the_store_lock(svc, audit, monkeypatch):
    """A slot replaced after the first check is caught by the precondition the service runs."""
    world = await _world(svc, audit)
    _stop(world, MANUAL_STOP_REASON)
    seen: dict[str, Any] = {}

    async def _capture(**kwargs: Any) -> tuple[None, str, int]:
        seen.update(kwargs)
        return None, "captured", 409

    monkeypatch.setattr(autonudge_authz, "authorize_and_update_nudge", _capture)
    assert await _bounded(world.nudges.update(world.own.id, active=True)) is None
    check = seen["precondition"]
    row = world.svc.get_by_id(world.own.id)
    assert check(row) is True
    world.state._slots[KEY] = _slot(KEY, OTHER)
    assert check(row) is False, "another app's slot now holds the key"
    del world.state._slots[KEY]
    assert check(row) is False, "no live slot holds the key"
    world.state._slots[KEY] = _slot()
    row.stopped_reason = CYCLE_CAP_REASON
    assert check(row) is False, "the host stopped it for a bound meanwhile"
    assert seen["active"] is True and seen.get("fresh_run", False) is False
    assert seen["source"] == f"app:{APP}"


@pytest.mark.asyncio
async def test_a_precondition_that_fails_under_the_lock_writes_nothing(svc, audit):
    world = await _world(svc, audit)
    _stop(world, MANUAL_STOP_REASON)

    async def _race() -> Any:
        return await autonudge_authz.authorize_and_update_nudge(
            svc=world.svc,
            loop_id=world.own.id,
            active=True,
            precondition=lambda _row: False,
            source=f"app:{APP}",
        )

    loop, error, status = await _bounded(_race())
    assert (loop, status) == (None, 409) and error
    assert world.svc.get_by_id(world.own.id).active is False


# ── what the seam refuses ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_another_apps_loop_is_refused_with_one_denial_row(svc, audit):
    world = await _world(svc, audit)
    with pytest.raises(ChatSlotRefused):
        await _bounded(world.nudges.update(world.other.id, active=False))
    assert world.svc.get_by_id(world.other.id).active is True
    assert world.audit.denials == [
        (APP, "autonudge_update", OTHER_KEY, update_mod.NOT_OWN_LOOP_DENIED)
    ]


@pytest.mark.asyncio
async def test_a_loop_on_a_slot_that_is_not_live_is_not_the_apps(svc, audit):
    world = await _world(svc, audit)
    del world.state._slots[KEY]
    with pytest.raises(ChatSlotRefused):
        await _bounded(world.nudges.update(world.own.id, active=False))
    assert world.svc.get_by_id(world.own.id).active is True


@pytest.mark.asyncio
async def test_an_unknown_loop_is_refused(svc, audit):
    world = await _world(svc, audit)
    with pytest.raises(ChatSlotRefused):
        await _bounded(world.nudges.update("no-such-loop", active=False))
    assert world.audit.denials == [(APP, "autonudge_update", "", update_mod.NOT_OWN_LOOP_DENIED)]


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.asyncio
async def test_a_structured_monitor_on_the_apps_slot_is_refused_untouched(svc, audit, active):
    """The generic updater leaves a monitor row unchanged, so the seam never reports it paused."""
    world = await _world(svc, audit)
    monitor = await _bounded(
        world.svc.add_monitor(
            slot_key=KEY,
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
        )
    )
    if active:
        monitor.active = False
        monitor.stopped_reason = MANUAL_STOP_REASON
    before = (monitor.active, monitor.stopped_reason)
    assert await _bounded(world.nudges.update(monitor.id, active=active)) is None
    row = world.svc.get_by_id(monitor.id)
    assert (row.active, row.stopped_reason) == before
    assert world.audit.rows == []
    assert world.audit.denials == [
        (APP, "autonudge_update", KEY, update_mod.STRUCTURED_MONITOR_DENIED)
    ]


@pytest.mark.asyncio
async def test_update_is_not_offered_inside_nudge_maintenance(svc, audit):
    world = await _world(svc, audit)
    view = AppNudges(ChatSlotSDK(APP), world.svc, world.state, maintenance=True)
    with pytest.raises(ChatSlotRefused):
        await _bounded(view.update(world.own.id, active=False))
    assert world.svc.get_by_id(world.own.id).active is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"active": "false"},
        {"active": 0},
        {"active": True, "stopped_reason": "done"},
        {"active": False, "stopped_reason": "Done"},
        {"active": False, "stopped_reason": "a-b"},
        {"active": False, "stopped_reason": "_x"},
        {"active": False, "stopped_reason": "x" * 49},
        {"active": False, "stopped_reason": ""},
        {"active": False, "stopped_reason": 7},
    ],
)
@pytest.mark.asyncio
async def test_a_malformed_call_raises_and_writes_nothing(svc, audit, kwargs):
    world = await _world(svc, audit)
    with pytest.raises(ValueError):
        await _bounded(world.nudges.update(world.own.id, **kwargs))
    assert world.svc.get_by_id(world.own.id).active is True
    assert world.audit.rows == [] and world.audit.denials == []


@pytest.mark.asyncio
async def test_a_failed_audit_writes_nothing(svc, audit, monkeypatch):
    world = await _world(svc, audit)

    def _broken() -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(
        autonudge_authz,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: _broken()),
    )
    assert await _bounded(world.nudges.update(world.own.id, active=False)) is None
    assert world.svc.get_by_id(world.own.id).active is True


@pytest.mark.asyncio
async def test_the_chokepoint_records_a_reason_only_on_a_pause(svc, audit):
    world = await _world(svc, audit)

    async def _call() -> Any:
        return await autonudge_authz.authorize_and_update_nudge(
            svc=world.svc,
            loop_id=world.own.id,
            active=True,
            stopped_reason="anything",
            source=f"app:{APP}",
        )

    loop, error, status = await _bounded(_call())
    assert (loop, status) == (None, 400) and error
    assert world.svc.get_by_id(world.own.id).active is True
