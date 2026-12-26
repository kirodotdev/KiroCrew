"""``ChatSlotSDK.start_now``: an app's Start now on its own queued slot, on a real admission service."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_shared_crew_admission import A, S, _admit, _open, _service

from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.shared_crew import admission_entry, admission_gate
from kiro_crew.shared_crew import admission_start_now as sn
from kiro_crew.shared_crew.admission import Liveness, RuntimeOwnershipRef
from kiro_crew.shared_crew.identity import app_principal
from kiro_crew.testing.clock import ManualClock

pytestmark = pytest.mark.usefixtures("host_isolation")
APP, OTHER = "probe-app", "other-app"
BOUND = 30.0


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(start=30_000.0)


class _State:
    def __init__(self) -> None:
        self._slots: dict[str, Any] = {}

    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)

    def add(self, key: str, app: str | None) -> Any:
        slot = SimpleNamespace(key=key, running=False, task=None)
        if app is not None:
            slot._app = app
        self._slots[key] = slot
        return slot


@pytest.fixture
def wired(monkeypatch):
    """The admission service the SDK loads, a roomy memory reading, and the audit calls."""
    holder: dict[str, Any] = {}
    monkeypatch.setattr(
        admission_gate, "current_service", AsyncMock(side_effect=lambda: holder["svc"])
    )
    monkeypatch.setattr(sn, "read_host_memory", AsyncMock(return_value=(1.0, 64.0, "")))
    monkeypatch.setattr(admission_entry, "_PENDING_SLOTS", {})
    monkeypatch.setattr(admission_entry, "_RUNNING_SLOTS", {})
    with patch("kiro_crew.shared_crew.audit.schedule_action_audit") as audit:
        holder["audit"] = audit
        yield holder


async def _queue_on(svc: Any, state: _State, key: str, app: str | None) -> tuple[Any, str]:
    queued = await _admit(svc, session=key, digest=key)
    assert queued.queued
    admission_entry.mark_admission_pending(key, True, queued.work.work_id)
    return state.add(key, app), queued.work.work_id


async def _busy(svc: Any) -> None:
    assert (await _admit(svc, who=A, session="busy", digest="busy")).admitted


def test_the_level_that_adds_it_is_listed():
    assert APP_SDK_LEVEL >= 116


@pytest.mark.asyncio
async def test_an_app_starts_its_own_queued_slot(tmp_path, clock, wired):
    svc = wired["svc"] = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    await _busy(svc)
    state = _State()
    slot, work_id = await _queue_on(svc, state, f"{APP}-job", APP)
    body = await asyncio.wait_for(ChatSlotSDK(APP).start_now(state, slot), BOUND)
    assert body["started"] is True and body["forced"] is True
    assert body["over"] == ["principal"]
    assert body["start_now"] == {"in_use": 1, "max": sn.START_NOW_EXTRA_MAX}
    assert body["work"]["work_id"] == work_id
    record = await svc.current_work(work_id)
    assert record.state is S.ADMITTED and record.extra["forced_by"] == sn.CALLER_APP
    assert wired["audit"].call_count == 1
    kwargs = wired["audit"].call_args.kwargs
    assert kwargs["extra"]["caller"] == sn.CALLER_APP and kwargs["target"] == work_id
    assert kwargs["initiator"].principal == app_principal(APP)


@pytest.mark.asyncio
@pytest.mark.parametrize("whose", ["other_app", "owner", "stale"])
async def test_a_slot_that_is_not_the_app_s_live_slot_is_not_found(tmp_path, clock, wired, whose):
    svc = wired["svc"] = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    await _busy(svc)
    state = _State()
    app = {"other_app": OTHER, "owner": None, "stale": APP}[whose]
    slot, work_id = await _queue_on(svc, state, f"{APP}-job", app)
    if whose == "stale":
        state.add(slot.key, APP)
    body = await asyncio.wait_for(ChatSlotSDK(APP).start_now(state, slot), BOUND)
    assert body == {"error": "not found", "code": "slot_not_found"}
    assert svc.scheduler.is_queued(work_id) and svc.scheduler.forced_in_use() == 0
    assert wired["audit"].call_args.kwargs["extra"]["code"] == "slot_not_found"


@pytest.mark.asyncio
async def test_apps_together_hold_one_forced_turn_and_leave_the_owner_one(tmp_path, clock, wired):
    store = _open(tmp_path / "t.db", clock)
    svc = wired["svc"] = _service(store, clock, principal_concurrency=1, crew_concurrency=8)
    await _busy(svc)
    state = _State()
    first, _ = await _queue_on(svc, state, f"{APP}-a", APP)
    second, second_id = await _queue_on(svc, state, f"{OTHER}-b", OTHER)
    assert (await ChatSlotSDK(APP).start_now(state, first))["forced"] is True
    refused = await ChatSlotSDK(OTHER).start_now(state, second)
    assert refused["code"] == "start_now_limit"
    assert refused["error"] == "an app's early start is already running"
    assert refused["start_now"] == {"in_use": 1, "max": sn.START_NOW_EXTRA_MAX}
    assert svc.scheduler.is_queued(second_id)
    owner = await _admit(svc, session="owner", digest="owner")
    outcome = await sn.start_now(svc, owner.work.work_id, caller=sn.CALLER_DASHBOARD)
    assert outcome.forced and outcome.in_use == sn.START_NOW_EXTRA_MAX


@pytest.mark.asyncio
async def test_an_app_forced_turn_still_running_keeps_the_app_share_after_restart(
    tmp_path, clock, wired
):
    path = tmp_path / "t.db"
    store = _open(path, clock)
    svc = wired["svc"] = _service(store, clock, principal_concurrency=1, crew_concurrency=8)
    await _busy(svc)
    state = _State()
    slot, work_id = await _queue_on(svc, state, f"{APP}-a", APP)
    assert (await ChatSlotSDK(APP).start_now(state, slot))["forced"] is True
    work = store.get_sync(work_id)
    store.advance_sync(
        work,
        S.RUNNING,
        runtime=RuntimeOwnershipRef(work_id, containment_unit="kirocrew-rt-x.scope"),
    )
    store.tasks.close()
    alive = lambda r: Liveness.ALIVE if r.containment_unit else Liveness.STOPPED  # noqa: E731
    svc2 = wired["svc"] = _service(
        _open(path, clock), clock, principal_concurrency=1, crew_concurrency=8, liveness=alive
    )
    await svc2.ensure_ready()
    assert svc2.scheduler.forced_in_use(by_app=True) == 1
    later, later_id = await _queue_on(svc2, state, f"{OTHER}-b", OTHER)
    assert (await ChatSlotSDK(OTHER).start_now(state, later))["code"] == "start_now_limit"
    assert svc2.scheduler.is_queued(later_id)


@pytest.mark.asyncio
async def test_a_slot_with_nothing_waiting_answers_the_route_s_not_queued(tmp_path, clock, wired):
    wired["svc"] = _service(_open(tmp_path / "t.db", clock), clock)
    state = _State()
    slot = state.add(f"{APP}-idle", APP)
    body = await ChatSlotSDK(APP).start_now(state, slot)
    assert body == {"error": "The requested turn is not queued on this tab.", "code": "not_queued"}


@pytest.mark.asyncio
async def test_a_turn_already_running_is_not_what_start_now_reports_started(tmp_path, clock, wired):
    svc = wired["svc"] = _service(_open(tmp_path / "t.db", clock), clock)
    state = _State()
    slot = state.add(f"{APP}-run", APP)
    running = await _admit(svc, session=slot.key, digest="run")
    admission_entry._RUNNING_SLOTS[slot.key] = running.work.work_id
    body = await ChatSlotSDK(APP).start_now(state, slot)
    assert body["code"] == "not_queued"


@pytest.mark.asyncio
async def test_a_cancelled_caller_still_admits_and_records_the_forced_turn_once(
    tmp_path, clock, wired, monkeypatch
):
    svc = wired["svc"] = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    await _busy(svc)
    state = _State()
    slot, work_id = await _queue_on(svc, state, f"{APP}-job", APP)
    real, entered, release = svc._store.advance, asyncio.Event(), asyncio.Event()

    async def slow(work, to, **kw):
        if to is S.ADMITTED:
            entered.set()
            await release.wait()
        return await real(work, to, **kw)

    monkeypatch.setattr(svc._store, "advance", slow)
    call = asyncio.ensure_future(ChatSlotSDK(APP).start_now(state, slot))
    await asyncio.wait_for(entered.wait(), BOUND)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    release.set()
    admitted = await asyncio.wait_for(svc.wait_admitted(work_id), BOUND)
    assert admitted.state is S.ADMITTED
    await asyncio.wait_for(svc.drain_promotions(), BOUND)
    assert wired["audit"].call_count == 1
    kwargs = wired["audit"].call_args.kwargs
    assert (kwargs["target"], kwargs["extra"]["forced"], kwargs["extra"]["caller"]) == (
        work_id,
        True,
        "app",
    )
