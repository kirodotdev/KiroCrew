"""``POST /api/chat/slots/{slot}/start-now``: each answer, and that only the machine owner gets one."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_shared_crew_entry_points import ALICE
from test_shared_crew_entry_points import service as _service
from test_shared_crew_teammate_owner_access import OWNER, TEAMMATES, _fresh, _publish  # noqa: F401

from kiro_crew.config.sections_shared_crew import effective_limits, shared_crew_config_from
from kiro_crew.dashboard.token_auth import _start_now_refused
from kiro_crew.shared_crew import admission_entry
from kiro_crew.shared_crew import admission_start_now as sn
from kiro_crew.shared_crew import routes_admission
from kiro_crew.shared_crew.admission import OperationKind, OperationState
from kiro_crew.shared_crew.identity import app_principal
from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates

pytestmark = pytest.mark.usefixtures("host_isolation")
service = _service
TAB = "tab-start-now"
_SLOT = SimpleNamespace(key=TAB)
PATH = f"/api/chat/slots/{TAB}/start-now"
START = routes_admission.START_NOW_PATH


@pytest.fixture(autouse=True)
def _roomy(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sn, "read_host_memory", AsyncMock(return_value=(1.0, 64.0, "")))


def _app() -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={TAB: _SLOT})
    return app


def _request(who: str = "owner", slot: str = TAB, named: str | None = None) -> Any:
    request = make_mocked_request(
        "POST", f"/api/chat/slots/{slot}/start-now", app=_app(), match_info={"slot": slot}
    )
    if who == "app":
        request["app"] = "board-app"
    if who.startswith("internal"):
        request["internal_auth"] = True
    if who == "internal_with_owner_claims":
        request["app"] = ""  # refused even if it ever carried the owner's claims
    if who in ("app", "internal", "internal_with_owner_claims"):
        request["user"] = OWNER
    elif who != "unknown":
        _publish(request, who)

    async def body() -> dict:  # the turn the tab shows, unless a test names another
        pend = admission_entry._PENDING_SLOTS.get(TAB) or admission_entry._RUNNING_SLOTS.get(TAB)
        return {"work_id": pend if named is None else named}

    request.json = body
    return request


async def _call(who: str = "owner", slot: str = TAB, named: str | None = None) -> tuple[int, dict]:
    resp = await routes_admission.api_slot_start_now(_request(who, slot, named))
    return resp.status, json.loads(resp.text)


async def _queue(service, n: int = 1) -> list[str]:
    kw = {"budget_key": ALICE, "operation": OperationKind.CHAT_TURN}
    await service.admit(session_key="dashboard:busy", idempotency_key="start-now-busy-01", **kw)
    ids = []
    for i in range(n):
        key = f"start-now-wait-{i:02d}"
        admission = await service.admit(session_key=f"dashboard:wait{i}", idempotency_key=key, **kw)
        assert admission.queued and admission.work
        ids.append(admission.work.work_id)
    return ids


def _pend(work_id: str) -> None:
    admission_entry.mark_admission_pending(TAB, True, work_id)


def test_the_path_is_owner_only_for_teammates():
    assert is_owner_only_for_teammates(SimpleNamespace(path=PATH, method="POST"))
    assert not is_owner_only_for_teammates(SimpleNamespace(path=PATH[:-9] + "stop", method="POST"))


@pytest.mark.asyncio
async def test_a_service_that_cannot_load_is_a_recorded_500(monkeypatch):
    broken = AsyncMock(side_effect=ValueError("dashboard.shared_crew is not an object"))
    monkeypatch.setattr(routes_admission.admission_gate, "current_service", broken)
    seen = _counted(monkeypatch)
    status, body = await _call()
    assert (status, body["code"]) == (500, "runtime_error")
    assert [kw["outcome"].reason for kw in seen] == [sn.ReasonCode.RUNTIME_ERROR]
    assert [kw["session_key"] for kw in seen] == [f"dashboard:{TAB}"]


@pytest.mark.asyncio
async def test_the_owner_starts_the_queued_turn(service, monkeypatch):
    (work_id,) = await _queue(service)
    _pend(work_id)
    seen = _counted(monkeypatch)
    status, body = await _call()
    assert [kw["outcome"].forced for kw in seen] == [True]
    assert (status, body["started"], body["forced"]) == (200, True, True)
    assert body["over"] == ["principal"]
    assert body["start_now"] == {"in_use": 1, "max": sn.START_NOW_EXTRA_MAX}
    assert body["work"]["work_id"] == work_id


@pytest.mark.asyncio
async def test_a_repeat_answers_started_without_forcing(service):
    (work_id,) = await _queue(service)
    _pend(work_id)
    assert (await _call())[1]["forced"] is True
    status, body = await _call()
    assert (status, body["started"], body["forced"]) == (200, True, False)
    assert "over" not in body and service.scheduler.forced_in_use() == 1


@pytest.mark.asyncio
async def test_no_waiting_turn_is_409_not_queued(service, monkeypatch):
    seen = _counted(monkeypatch)
    status, body = await _call()
    assert (status, body["code"]) == (409, "not_queued")
    assert [(kw["session_key"], kw["target"]) for kw in seen] == [(f"dashboard:{TAB}", "")]


@pytest.mark.asyncio
async def test_a_third_start_is_429_with_the_usage(service):
    cap = sn.START_NOW_EXTRA_MAX
    *allowed, extra = await _queue(service, cap + 1)
    for work_id in allowed:
        _pend(work_id)
        assert (await _call())[0] == 200
    _pend(extra)
    status, body = await _call()
    assert (status, body["code"]) == (429, "start_now_limit")
    assert body["start_now"] == {"in_use": cap, "max": cap}


@pytest.mark.asyncio
@pytest.mark.parametrize(("available", "error"), [(1.0, "low on"), (-1.0, "unavailable")])
async def test_low_or_unreadable_memory_is_503(service, monkeypatch, available, error):
    monkeypatch.setattr(sn, "read_host_memory", AsyncMock(return_value=(4.0, available, "")))
    (work_id,) = await _queue(service)
    _pend(work_id)
    status, body = await _call()
    assert (status, body["code"]) == (503, "memory_floor") and error in body["error"]
    assert service.scheduler.is_queued(work_id)


async def _noted(reads: list[str], what: str) -> None:
    reads.append(what)


def _counted(monkeypatch) -> list[dict]:
    seen: list[dict] = []
    monkeypatch.setattr(sn, "record_attempt", lambda **kw: seen.append(kw))
    return seen


@pytest.mark.asyncio
async def test_a_cancelled_caller_still_records_its_forced_start_once(service, monkeypatch):
    (work_id,) = await _queue(service)
    _pend(work_id)
    seen = _counted(monkeypatch)
    real, entered, release = service._store.advance, asyncio.Event(), asyncio.Event()

    async def slow(work, to, **kw):
        if to is OperationState.ADMITTED:
            entered.set()
            await release.wait()
        return await real(work, to, **kw)

    monkeypatch.setattr(service._store, "advance", slow)
    call = asyncio.ensure_future(_call())
    await asyncio.wait_for(entered.wait(), 30)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    release.set()
    await asyncio.wait_for(service.drain_promotions(), 30)
    outcomes = [(kw["outcome"].started, kw["outcome"].forced, kw["target"]) for kw in seen]
    assert outcomes == [(True, True, work_id)]


_REFUSED = [*TEAMMATES, "internal", "internal_with_owner_claims", "other", "unknown", "app"]


@pytest.mark.asyncio
@pytest.mark.parametrize("who", _REFUSED)
async def test_every_caller_but_the_owner_is_403_and_recorded_once(service, monkeypatch, who):
    seen = _counted(monkeypatch)
    (work_id,) = await _queue(service)
    _pend(work_id)
    status, body = await _call(who)
    code = "app_token_not_allowed" if who == "app" else "owner_only"
    assert (status, body["code"]) == (403, code)
    assert service.scheduler.is_queued(work_id)
    caller = sn.caller_of(_request(who))
    assert caller == ("app" if who == "app" else "internal" if "internal" in who else "dashboard")
    assert [kw["caller"] for kw in seen] == [caller]


@pytest.mark.asyncio
async def test_the_capacity_answer_carries_start_now_usage(service):
    async def usage() -> dict:
        resp = await routes_admission.api_capacity(make_mocked_request("GET", "/x"))
        return json.loads(resp.text)["start_now"]

    (work_id,) = await _queue(service)
    assert await usage() == {"in_use": 0, "max": sn.START_NOW_EXTRA_MAX}
    _pend(work_id)
    await _call()
    assert await usage() == {"in_use": 1, "max": sn.START_NOW_EXTRA_MAX}


@pytest.mark.asyncio
async def test_the_capacity_answer_says_whether_a_crew_limit_is_set(service):
    async def flag() -> bool:
        resp = await routes_admission.api_capacity(make_mocked_request("GET", "/x"))
        return json.loads(resp.text)["crew_concurrency_set"]

    assert await flag() is True
    unset = effective_limits(shared_crew_config_from({"admission_enabled": True}))
    await service.set_limits(unset)
    assert await flag() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_the_owner_only_table_alone_decides_a_teammate(service, monkeypatch, who):
    from kiro_crew.shared_crew import teammate_rules

    rows = tuple(r for r in teammate_rules.OWNER_RULES if r.action != "start_now.use")
    monkeypatch.setattr(teammate_rules, "OWNER_RULES", rows)
    (work_id,) = await _queue(service)
    _pend(work_id)
    status, body = await _call(who)
    assert (status, body["started"]) == (200, True)


@pytest.mark.asyncio
async def test_a_retry_after_the_turn_began_running_is_200_already_started(service, monkeypatch):
    (work_id,) = await _queue(service)
    parked = {admission_entry.QUEUED_WORK_META_KEY: "w_" + "0" * 32}  # behind it on the tab
    monkeypatch.setattr(_SLOT, "_queue", [{"id": "q1", "meta": parked}], raising=False)
    _pend(work_id)
    assert (await _call())[1]["forced"] is True
    admission_entry.mark_admission_pending(TAB, False)
    admission_entry._RUNNING_SLOTS[TAB] = work_id
    status, body = await _call()
    assert (status, body["started"], body["forced"]) == (200, True, False)


@pytest.mark.asyncio
async def test_a_retry_naming_a_finished_turn_leaves_the_next_one_queued(service, monkeypatch):
    first, second = await _queue(service, 2)
    _pend(second)
    seen = _counted(monkeypatch)
    status, body = await _call(named=first)
    assert (status, body["code"], service.scheduler.forced_in_use()) == (409, "not_queued", 0)
    assert body["error"] == "The requested turn is not queued on this tab."
    await _call(named="free text, not a work id")
    assert [kw["target"] for kw in seen] == [first, ""]


@pytest.mark.asyncio
async def test_admitted_chat_turn_keeps_the_work_id_until_the_turn_settles():
    class _Admission:
        work = SimpleNamespace(work_id="w_running")

        async def run(self, turn, *, revalidate):
            assert admission_entry.startable_work_id(_SLOT, "w_running") == "w_running"
            assert await revalidate() is None
            return await turn

    async def turn():
        return admission_entry.admission_pending(TAB), admission_entry._RUNNING_SLOTS.get(TAB)

    seen = await admission_entry.admitted_chat_turn(
        TAB, _Admission(), turn(), still_live=lambda: True, on_ended=lambda: None
    )
    assert seen == (False, "w_running")
    assert admission_entry.startable_work_id(_SLOT, "w_running") == ""


@pytest.mark.asyncio
async def test_the_capacity_answer_reads_start_now_before_it_awaits(service, monkeypatch):
    reads: list[str] = []
    monkeypatch.setattr(sn, "forced_in_use", lambda _svc: reads.append("start_now") or {})
    monkeypatch.setattr(type(service), "enabled", True, raising=False)
    monkeypatch.setattr(service, "containment_report", lambda: _noted(reads, "containment"))
    await routes_admission.api_capacity(make_mocked_request("GET", "/x"))
    assert reads == ["start_now", "containment"]


@pytest.mark.asyncio
async def test_an_unknown_slot_is_the_uniform_404_recorded_once(service, monkeypatch):
    seen = _counted(monkeypatch)
    status, body = await _call(slot="no-such-tab")
    assert (status, body["code"]) == (404, "slot_not_found")
    want = [(sn.ReasonCode.NOT_QUEUED, sn.CALLER_DASHBOARD, "slot_not_found")]
    got = [(s["outcome"].reason, s["caller"], s["outcome"].detail.get("code")) for s in seen]
    assert got == want


def _routed(canonical: str, **claims: Any) -> Any:
    request = make_mocked_request("POST", PATH, app=_app(), match_info={"slot": TAB})
    request.match_info.route.resource.canonical = canonical
    request.update(claims)
    return request


@pytest.mark.parametrize(
    ("claims", "caller", "refusal"),
    [
        ({"app": "board-app"}, sn.CALLER_APP, sn.REASON_APP_TOKEN),
        ({"internal_auth": True}, sn.CALLER_INTERNAL, sn.REASON_OWNER_ONLY),
        ({}, sn.CALLER_DASHBOARD, sn.REASON_OWNER_ONLY),
    ],
)
def test_a_checkpoint_refusal_is_recorded_once(monkeypatch, claims, caller, refusal):
    seen = _counted(monkeypatch)
    assert routes_admission.record_checkpoint_refusal(_routed(START, **claims))
    assert [(s["caller"], s["refusal"]) for s in seen] == [(caller, refusal)]
    assert seen[0]["session_key"] == f"dashboard:{TAB}"
    assert seen[0]["actor"].principal.is_unknown == (not claims)  # app, else internal, kept


def test_a_refused_app_backend_is_recorded_as_its_app(monkeypatch):
    seen = _counted(monkeypatch)
    answer = _start_now_refused(_routed(START, internal_auth=True), "board-app")
    assert answer is not None and json.loads(answer.text)["code"] == "app_token_not_allowed"
    assert _start_now_refused(_routed("/api/chat/slots/{slot}/stop"), "board-app") is None
    want = [(sn.CALLER_APP, sn.REASON_APP_TOKEN, app_principal("board-app"))]
    assert [(s["caller"], s["refusal"], s["actor"].principal) for s in seen] == want


def test_a_checkpoint_refusal_on_another_route_is_not_recorded(monkeypatch):
    seen = _counted(monkeypatch)
    record = routes_admission.record_checkpoint_refusal
    assert not record(_routed("/api/chat/slots/{slot}/stop"))
    assert not record(SimpleNamespace(method="PUT", match_info={}))  # a bare test request
    assert seen == []


@pytest.mark.parametrize("start_now", [True, False])
def test_an_app_scope_refusal_of_start_now_is_its_own_code_recorded_once(monkeypatch, start_now):
    from kiro_crew.dashboard.token_auth_app_scope import _enforce_app_scope

    seen = _counted(monkeypatch)
    canonical = START if start_now else "/api/chat/slots/{slot}/stop"
    resp = _enforce_app_scope(_routed(canonical, app="board-app"), "board-app", PATH)
    assert resp is not None and resp.status == 403
    assert (json.loads(resp.text)["code"] == "app_token_not_allowed") is start_now
    want = [(sn.CALLER_APP, sn.REASON_APP_TOKEN, app_principal("board-app"))] * start_now
    assert [(s["caller"], s["refusal"], s["actor"].principal) for s in seen] == want


@pytest.mark.asyncio
async def test_the_slot_ownership_checkpoint_records_its_refusal(monkeypatch):
    from kiro_crew.dashboard import slot_ownership

    refused = web.json_response({"code": "owner_only"}, status=403)

    handler = AsyncMock(side_effect=AssertionError("the handler must not run"))
    monkeypatch.setattr(slot_ownership, "slot_route_denial", AsyncMock(return_value=refused))
    seen: list[Any] = []
    monkeypatch.setattr(routes_admission, "record_checkpoint_refusal", seen.append)
    request = _routed(START)
    assert await slot_ownership.slot_ownership_middleware(request, handler) is refused
    assert seen == [request]


def test_clearing_a_finished_turn_keeps_its_successors_pending_id():
    admission_entry.mark_admission_pending(TAB, True, "w_next")
    admission_entry.mark_admission_pending(TAB, False, "w_done")
    assert admission_entry.startable_work_id(_SLOT, "w_next") == "w_next"
    admission_entry.mark_admission_pending(TAB, False, "w_next")
    assert not admission_entry.admission_pending(TAB)


@pytest.mark.asyncio
@pytest.mark.parametrize(("tail", "loads"), [("/start-now", False), ("/fork", True)])
async def test_start_now_loads_no_transcript_window(monkeypatch, tail, loads):
    from kiro_crew.dashboard import slot_ownership

    load = AsyncMock()
    monkeypatch.setattr(slot_ownership, "load_window_off_loop", load)
    request = _request()
    request.match_info.route.resource.canonical = "/api/chat/slots/{slot}" + tail
    await slot_ownership.load_routed_slot_window(request)
    assert load.await_count == int(loads)
