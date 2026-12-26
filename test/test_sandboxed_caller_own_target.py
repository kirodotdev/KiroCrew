"""A sandboxed internal caller acts only on the cron jobs and Task Runner runs it owns.

``X-Internal-Secret`` is readable inside the agent sandbox, and such a caller has no
app claim, so the owner gate (``require_owner_for_dashboard_caller``) lets it through.
``own_target_refusal`` holds it to objects whose recorded session is its attested
one: a cron job's ``session_key`` or its own ``cron:<id>``, a run's origin. The deny
rows below are those bad cases on the cron and Task Runner routes; the legit rows are
the uses that must keep working, pinned beside them.

Kernel placement is patched at its one read (``_caller_on_host``); ``peer_verified``
stands in for the transport attestation ``token_auth`` sets.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from handlers_taskrunner_coverage_helpers import _body, _request, _runner

from kiro_crew.dashboard import sandboxed_internal_caller as sic
from kiro_crew.dashboard.handlers import cron
from kiro_crew.dashboard.handlers import taskrunner as tr
from kiro_crew.taskrunner import Project as TaskRun

pytestmark = pytest.mark.asyncio

ALICE = "dashboard:alice"
BOB = "dashboard:bob"


@pytest.fixture(autouse=True)
def _placement(_floor_monkeypatch):
    """Off the host on Linux unless a test says otherwise; no execution record on disk."""
    monkeypatch = _floor_monkeypatch
    place = SimpleNamespace(on_host=False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.token_auth_sessionless._caller_on_host", lambda r: place.on_host
    )
    monkeypatch.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "linux")
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    monkeypatch.setattr(sic, "sel", lambda: MagicMock())
    return place


def _caller(req: web.Request, kind: str, session: str = "") -> web.Request:
    """``internal`` (secret, attested), ``unattested`` (secret, bare header), ``app``, ``owner``."""
    if kind in ("internal", "unattested"):
        req["internal_auth"] = True
        req.pop("app", None)
        if kind == "internal" and session:
            req["peer_verified"] = True
    elif kind == "app":
        req["internal_auth"] = True
        req["app"] = "someapp"
    return req


# ── cron ──

_JOBS = {
    "j-alice": SimpleNamespace(
        id="j-alice", name="alice job", created_by="", session_key=ALICE, enabled=True
    ),
    "j-script": SimpleNamespace(
        id="j-script", name="script job", created_by="", session_key="", enabled=True
    ),
}


def _cron_state() -> SimpleNamespace:
    history = SimpleNamespace(
        get_job_history=AsyncMock(return_value=([], 0)),
        get_run_detail=AsyncMock(return_value={"summary": "s"}),
        get_all_history=AsyncMock(
            side_effect=lambda job_ids=None, **_kw: (
                [{"job_id": j} for j in sorted(job_ids if job_ids is not None else _JOBS)],
                len(job_ids if job_ids is not None else _JOBS),
            )
        ),
    )
    crons = SimpleNamespace(
        get_job=_JOBS.get,
        get_job_async=AsyncMock(side_effect=lambda jid, **_kw: _JOBS.get(jid)),
        list_jobs=lambda **_kw: list(_JOBS.values()),
        list_jobs_async=AsyncMock(return_value=list(_JOBS.values())),
        get_history=lambda: history,
        trigger_run=MagicMock(return_value=True),
        cancel=AsyncMock(return_value=True),
        ack_job_async=AsyncMock(return_value=True),
        claims_held=lambda: False,
        raise_if_store_unreadable=lambda: None,
        _jobs=None,
    )
    return SimpleNamespace(
        crons=crons,
        push_refresh=lambda _n: None,
        _notification_log=[],
        conversation_log=None,
    )


_CRON_ROUTES = {
    "run": ("POST", "/api/crons/{}/run", cron.api_cron_run),
    "cancel": ("POST", "/api/crons/{}/cancel", cron.api_cron_cancel),
    "ack": ("POST", "/api/crons/{}/ack", cron.api_cron_ack),
    "history": ("GET", "/api/crons/{}/history", cron.api_cron_history),
    "history_detail": ("GET", "/api/crons/{}/history/r1", cron.api_cron_history_detail),
    "to_chat": ("POST", "/api/crons/{}/to-chat", cron.api_cron_to_chat),
}


def _cron_request(state, route: str, job_id: str, kind: str, session: str) -> web.Request:
    method, path, _ = _CRON_ROUTES[route]
    app = web.Application()
    app["state"] = state
    headers = {"X-Session-Key": session} if session else {}
    match = {"job_id": job_id, **({"run_id": "r1"} if route == "history_detail" else {})}
    req = make_mocked_request(
        method, path.format(job_id), app=app, headers=headers, match_info=match
    )
    if route == "ack":
        req.json = AsyncMock(return_value={})  # type: ignore[method-assign]
    return _caller(req, kind, session)


async def _cron(route: str, job_id: str, kind: str, session: str) -> tuple[int, dict, Any]:
    state = _cron_state()
    resp = await _CRON_ROUTES[route][2](_cron_request(state, route, job_id, kind, session))
    body = json.loads(resp.text) if resp.content_type == "application/json" else {}
    return resp.status, body, state


@pytest.mark.parametrize("route", sorted(_CRON_ROUTES))
async def test_deny_sandboxed_caller_on_another_sessions_job(route) -> None:
    status, body, state = await _cron(route, "j-alice", "internal", BOB)
    assert (status, body.get("code")) == (403, "owner_only")
    state.crons.trigger_run.assert_not_called()
    state.crons.cancel.assert_not_awaited()
    state.crons.ack_job_async.assert_not_awaited()


async def test_deny_sandboxed_caller_naming_no_session_on_a_cron_job() -> None:
    status, body, state = await _cron("run", "j-alice", "internal", "")
    assert (status, body.get("code")) == (403, "session_required")
    state.crons.trigger_run.assert_not_called()


async def test_deny_a_cron_on_another_cron_job() -> None:
    status, body, _ = await _cron("run", "j-alice", "internal", "cron:j-script")
    assert (status, body.get("code")) == (403, "owner_only")


#: (route, job, caller kind, session): uses that must keep working.
_CRON_LEGIT = [
    # cron_trigger / cron_list from the session that made the job.
    ("run", "j-alice", "internal", ALICE),
    ("history", "j-alice", "internal", ALICE),
    ("history_detail", "j-alice", "internal", ALICE),
    ("cancel", "j-alice", "internal", ALICE),
    # A script cron on its own job, and an LLM cron's run-scoped key (job id compared).
    ("run", "j-script", "internal", "cron:j-script"),
    ("history", "j-script", "internal", "cron:j-script:run7"),
    # `kirocrew cron trigger` / `cancel` from the person's terminal: a host caller.
    ("run", "j-alice", "host", ""),
    ("cancel", "j-alice", "host", BOB),
]


@pytest.mark.parametrize("route,job_id,kind,session", _CRON_LEGIT)
async def test_legit_cron_use_keeps_working(_placement, route, job_id, kind, session) -> None:
    _placement.on_host = kind == "host"
    status, body, state = await _cron(
        route, job_id, "internal" if kind == "host" else kind, session
    )
    assert status == 200, body
    if route == "run":
        state.crons.trigger_run.assert_called_once()


async def test_deny_unified_history_lists_only_the_callers_own_jobs() -> None:
    state = _cron_state()
    req = _cron_request(state, "history", "j-alice", "internal", BOB)
    resp = await cron.api_cron_history_all(req)
    assert json.loads(resp.text)["runs"] == []
    req = _cron_request(state, "history", "j-alice", "internal", ALICE)
    resp = await cron.api_cron_history_all(req)
    assert [r["job_id"] for r in json.loads(resp.text)["runs"]] == ["j-alice"]


async def test_legit_unified_history_for_a_host_caller_lists_every_job(_placement) -> None:
    _placement.on_host = True
    state = _cron_state()
    resp = await cron.api_cron_history_all(_cron_request(state, "history", "x", "internal", ""))
    assert [r["job_id"] for r in json.loads(resp.text)["runs"]] == ["j-alice", "j-script"]


async def test_deny_a_store_that_cannot_confirm_the_owner_answers_409() -> None:
    from kiro_crew.cron import CronStoreBusy

    state = _cron_state()
    state.crons.get_job_async = AsyncMock(side_effect=CronStoreBusy("busy"))
    resp = await cron.api_cron_history(
        _cron_request(state, "history", "j-alice", "internal", ALICE)
    )
    assert resp.status == 409


async def test_deny_unified_history_when_the_store_cannot_confirm_owners() -> None:
    from kiro_crew.cron import CronStoreBusy

    state = _cron_state()
    state.crons.list_jobs_async = AsyncMock(side_effect=CronStoreBusy("busy"))
    req = _cron_request(state, "history", "j-alice", "internal", ALICE)
    resp = await cron.api_cron_history_all(req)
    assert (resp.status, json.loads(resp.text)["code"]) == (409, "cron_store_busy")
    state.crons.get_history().get_all_history.assert_not_awaited()


@pytest.mark.parametrize("store_call", ["get_job_async", "list_jobs_async"])
@pytest.mark.parametrize(
    "exc_name,reason", [("CronStoreBusy", "busy"), ("CronStoreUnreadable", "unreadable")]
)
async def test_an_owner_check_the_store_cannot_answer_leaves_an_error_row(
    monkeypatch, store_call, exc_name, reason
) -> None:
    import kiro_crew.cron as cron_mod

    rows: list[dict] = []
    monkeypatch.setattr(
        sic, "sel", lambda: SimpleNamespace(log_api_access=lambda **e: rows.append(e))
    )
    state = _cron_state()
    setattr(state.crons, store_call, AsyncMock(side_effect=getattr(cron_mod, exc_name)("x")))
    req = _cron_request(state, "history", "j-alice", "internal", ALICE)
    handler = cron.api_cron_history if store_call == "get_job_async" else cron.api_cron_history_all
    resp = await handler(req)
    assert resp.status == 409
    assert [(r["caller"], r["outcome"]) for r in rows] == [(ALICE, "error")]
    assert reason in rows[0]["error"]


@pytest.mark.parametrize("route,status", [("run", 404), ("cancel", 404), ("history", 403)])
async def test_a_missing_job_answers_the_routes_own_404_only_on_run_and_cancel(
    route, status
) -> None:
    """``cron_trigger`` on a one-shot that ran and removed itself gets 404, not 403; the
    404 names no last run, which only an owner may read."""
    state = _cron_state()
    state.crons.list_jobs = lambda **_kw: []
    state.crons.list_jobs_async = AsyncMock(return_value=[])
    state.crons.get_history().get_job_history = AsyncMock(
        return_value=([{"started_at": 1_700_000_000}], 1)
    )
    resp = await _CRON_ROUTES[route][2](_cron_request(state, route, "gone1234", "internal", ALICE))
    assert resp.status == status
    assert "last_run_at" not in json.loads(resp.text)


@pytest.mark.parametrize("note_job,status", [("j-script", 403), ("j-alice", 200)])
async def test_ack_is_held_to_its_own_jobs_notification(monkeypatch, note_job, status) -> None:
    """Deny: another job's notification by its timestamp; legit: the job's own note."""
    rows: list[dict] = []
    monkeypatch.setattr(
        sic, "sel", lambda: SimpleNamespace(log_api_access=lambda **e: rows.append(e))
    )
    state = _cron_state()
    state._notification_log = [{"ts": "t1", "kind": "cron", "job_id": note_job}]
    state.ack_notification = AsyncMock(return_value=True)
    state._rewrite_notifications_async = AsyncMock(return_value=True)
    req = _request(
        state,
        "POST",
        "/api/crons/j-alice/ack",
        match_info={"job_id": "j-alice"},
        json_body={"ts": "t1"},
        session=ALICE,
    )
    resp = await cron.api_cron_ack(_caller(req, "internal", ALICE))
    assert resp.status == status, resp.text
    if status == 403:
        state.crons.ack_job_async.assert_not_awaited()
        assert any(r.get("operation") == "crons.ack" and r.get("outcome") == "denied" for r in rows)


async def test_an_admitted_and_a_refused_decision_each_write_a_row(monkeypatch) -> None:
    rows: list[dict] = []
    monkeypatch.setattr(
        sic, "sel", lambda: SimpleNamespace(log_api_access=lambda **e: rows.append(e))
    )
    await _cron("history", "j-alice", "internal", ALICE)
    await _cron("history", "j-alice", "internal", BOB)
    assert [(r["caller"], r["outcome"]) for r in rows] == [(ALICE, "allowed"), (BOB, "denied")]


# ── Task Runner ──


def _tr_state(runner) -> SimpleNamespace:
    return SimpleNamespace(
        task_runner=runner,
        _refine_task=None,
        _refine_origin=ALICE,
        _refine_status="idle",
        _refine_text="",
        _refine_error="",
        _refine_input="",
        _refine_answer_future=None,
    )


def _tr_runner(tmp_path):
    runner = _runner(tmp_path)
    runner._runs["r-alice"] = TaskRun("s.md", "s", task_id="r-alice", status="planned")
    runner._runs["r-bob"] = TaskRun("s.md", "s", task_id="r-bob", status="planned")
    runner._run_session_keys = {"r-alice": ALICE, "r-bob": BOB}
    runner.status = MagicMock(
        return_value={
            "runs": [
                {"task_id": "r-alice", "source": "mcp"},
                {"task_id": "r-bob", "source": "mcp"},
            ]
        }
    )
    runner.update_task = AsyncMock(return_value={})
    runner.update_plan = AsyncMock(side_effect=lambda tid, steps: runner._runs[tid])
    runner.plan_to_chat_context = MagicMock(return_value="plan")
    return runner


#: (handler, method, path, match_info, body): every Task Runner route that acts on one run.
_RUN_ROUTES = [
    (tr.api_taskrunner_cancel, "POST", "/api/taskrunner/cancel", {}, {"task_id": "r-alice"}),
    (tr.api_taskrunner_pause, "POST", "/api/taskrunner/x/pause", {"task_id": "r-alice"}, None),
    (tr.api_taskrunner_delete, "DELETE", "/api/taskrunner/x", {"task_id": "r-alice"}, None),
    (
        tr.api_taskrunner_rename,
        "PATCH",
        "/api/taskrunner/x/name",
        {"task_id": "r-alice"},
        {"name": "n"},
    ),
    (
        tr.api_taskrunner_update_task,
        "PATCH",
        "/api/taskrunner/x/tasks/0",
        {"task_id": "r-alice", "index": "0"},
        {"title": "t"},
    ),
    (tr.api_taskrunner_retry, "POST", "/api/taskrunner/x/retry", {"task_id": "r-alice"}, {}),
    (
        tr.api_taskrunner_plan_context,
        "GET",
        "/api/taskrunner/x/plan-context",
        {"task_id": "r-alice"},
        None,
    ),
    (
        tr.api_taskrunner_export_yaml,
        "GET",
        "/api/taskrunner/x/plan.yaml",
        {"task_id": "r-alice"},
        None,
    ),
    (tr.api_taskrunner_to_chat, "POST", "/api/taskrunner/x/to-chat", {"task_id": "r-alice"}, None),
    (
        tr.api_taskrunner_update_plan,
        "PUT",
        "/api/taskrunner/x/plan",
        {"task_id": "r-alice"},
        {"steps": []},
    ),
    (
        tr.api_taskrunner_execute_plan,
        "POST",
        "/api/taskrunner/x/execute",
        {"task_id": "r-alice"},
        {},
    ),
    (
        tr.api_taskrunner_from_chat,
        "POST",
        "/api/taskrunner/from-chat",
        {},
        {"task_id": "r-alice", "steps": [{"title": "s"}]},
    ),
]


def _tr_request(state, method, path, match_info, body, kind, session) -> web.Request:
    req = _request(
        state,
        method,
        path,
        match_info=match_info,
        json_body=body,
        body_present=body is not None,
        session=session,
    )
    return _caller(req, kind, session)


@pytest.mark.parametrize(
    "handler,method,path,match_info,body", _RUN_ROUTES, ids=lambda v: getattr(v, "__name__", "")
)
async def test_deny_sandboxed_caller_on_another_sessions_run(
    tmp_path, monkeypatch, handler, method, path, match_info, body
) -> None:
    monkeypatch.setattr(tr, "_task_runner_disabled", AsyncMock(return_value=None))
    runner = _tr_runner(tmp_path)
    state = _tr_state(runner)
    resp = await handler(_tr_request(state, method, path, match_info, body, "internal", BOB))
    assert (resp.status, _body(resp)["code"]) == (403, "owner_only")
    runner.cancel.assert_not_called()
    runner.pause.assert_not_called()
    runner.delete_run.assert_not_awaited()
    runner.update_task.assert_not_awaited()
    runner.update_plan.assert_not_awaited()
    assert runner._runs["r-alice"].name != "n"


@pytest.mark.parametrize(
    "handler,method,path,match_info,body",
    [
        r
        for r in _RUN_ROUTES
        if r[0]
        in (
            tr.api_taskrunner_rename,
            tr.api_taskrunner_update_task,
            tr.api_taskrunner_update_plan,
            tr.api_taskrunner_cancel,
            tr.api_taskrunner_plan_context,
        )
    ],
    ids=lambda v: getattr(v, "__name__", ""),
)
async def test_legit_sandboxed_caller_on_its_own_run(
    tmp_path, handler, method, path, match_info, body
) -> None:
    runner = _tr_runner(tmp_path)
    resp = await handler(
        _tr_request(_tr_state(runner), method, path, match_info, body, "internal", ALICE)
    )
    assert resp.status == 200, _body(resp)


@pytest.mark.parametrize("kind", ["host", "app", "owner"])
async def test_legit_host_app_and_owner_are_not_held(tmp_path, _placement, kind) -> None:
    """The host CLI, an app token (its own controls) and the owner's browser are untouched."""
    _placement.on_host = kind == "host"
    runner = _tr_runner(tmp_path)
    req = _request(
        _tr_state(runner),
        "PATCH",
        "/api/taskrunner/x/name",
        match_info={"task_id": "r-alice"},
        json_body={"name": "n"},
        session=BOB if kind != "owner" else "",
    )
    if kind != "owner":
        _caller(req, "app" if kind == "app" else "unattested", BOB)
    resp = await tr.api_taskrunner_rename(req)
    assert resp.status == 200, _body(resp)


async def test_deny_status_lists_only_the_callers_own_runs(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tr, "runs_the_bell_leads_to", lambda state, runs: set())
    runner = _tr_runner(tmp_path)
    runner._workspace_dir = None
    req = _tr_request(_tr_state(runner), "GET", "/api/taskrunner", {}, None, "internal", BOB)
    resp = await tr.api_taskrunner_status(req)
    assert resp.status == 200
    assert [r["task_id"] for r in _body(resp)["runs"]] == ["r-bob"]


async def test_legit_owner_status_lists_every_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tr, "runs_the_bell_leads_to", lambda state, runs: set())
    runner = _tr_runner(tmp_path)
    resp = await tr.api_taskrunner_status(_request(_tr_state(runner), "GET", "/api/taskrunner"))
    assert [r["task_id"] for r in _body(resp)["runs"]] == ["r-alice", "r-bob"]


@pytest.mark.parametrize(
    "handler,method,path,body",
    [
        (tr.api_taskrunner_refine_status, "GET", "/api/taskrunner/refine", None),
        (tr.api_taskrunner_refine_cancel, "POST", "/api/taskrunner/refine/cancel", None),
        (tr.api_taskrunner_refine_answer, "POST", "/api/taskrunner/refine/answer", {"answer": "a"}),
    ],
    ids=lambda v: getattr(v, "__name__", ""),
)
@pytest.mark.parametrize("session,code", [(BOB, 403), (ALICE, None)])
async def test_refine_is_held_to_the_session_that_started_it(
    tmp_path, handler, method, path, body, session, code
) -> None:
    """Deny row for Bob; legit row for Alice, who started the refine."""
    state = _tr_state(_tr_runner(tmp_path))
    resp = await handler(_tr_request(state, method, path, {}, body, "internal", session))
    if code:
        assert (resp.status, _body(resp)["code"]) == (403, "owner_only")
    else:
        assert resp.status in (200, 409), _body(resp)  # 409: no pending question to answer


async def test_deny_refine_naming_a_session_nothing_attests(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tr, "_task_runner_disabled", AsyncMock(return_value=None))
    state = _tr_state(_tr_runner(tmp_path))
    req = _tr_request(
        state, "POST", "/api/taskrunner/refine", {}, {"input": "x"}, "unattested", ALICE
    )
    resp = await tr.api_taskrunner_refine(req)
    assert (resp.status, _body(resp)["code"]) == (409, "member_identity_unavailable")
    assert state._refine_task is None


def _sel_rows(monkeypatch) -> list[dict]:
    rows: list[dict] = []
    monkeypatch.setattr(
        sic, "sel", lambda: SimpleNamespace(log_api_access=lambda **e: rows.append(e))
    )
    return rows


async def test_deny_a_refine_replaced_while_the_caller_is_verified(tmp_path, monkeypatch) -> None:
    """The ownership check's ``allowed`` row is followed by the refusal's own row."""
    rows = _sel_rows(monkeypatch)
    state = _tr_state(_tr_runner(tmp_path))
    real = sic.own_target_refusal

    async def swapped(request, *owners):
        answer = await real(request, *owners)
        state._refine_task, state._refine_origin = MagicMock(), ""  # the owner started anew
        return answer

    monkeypatch.setattr(sic, "own_target_refusal", swapped)
    req = _tr_request(state, "POST", "/api/taskrunner/refine/cancel", {}, None, "internal", ALICE)
    resp = await tr.api_taskrunner_refine_cancel(req)
    assert (resp.status, _body(resp)["code"]) == (409, "refine_changed")
    state._refine_task.cancel.assert_not_called()
    assert [(r["outcome"], r["error"]) for r in rows][-1] == ("error", "the refine changed")


async def test_a_refine_that_ends_during_the_check_answers_409_not_500(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(tr, "_task_runner_disabled", AsyncMock(return_value=None))
    state = _tr_state(_tr_runner(tmp_path))
    running = MagicMock()
    running.done.return_value = False
    state._refine_task = running
    real = sic.is_sandboxed_internal_caller

    async def finishing(request):
        state._refine_task = None  # the refine's own finally ran during the check
        return await real(request)

    monkeypatch.setattr(sic, "is_sandboxed_internal_caller", finishing)
    req = _tr_request(
        state, "POST", "/api/taskrunner/refine", {}, {"input": "x"}, "internal", ALICE
    )
    resp = await tr.api_taskrunner_refine(req)
    assert (resp.status, _body(resp)["code"]) == (409, "refine_changed")


async def test_a_run_deleted_after_the_check_is_not_found_not_its_namesake(
    tmp_path, monkeypatch
) -> None:
    """Deny: the admitted run goes away while the body is read, and another session's run
    is named like its id; the edit answers 404 and touches neither, and the recheck's
    refusal is recorded after the check's ``allowed`` row."""
    rows = _sel_rows(monkeypatch)
    runner = _tr_runner(tmp_path)
    real = sic.own_target_refusal

    async def then_deleted(request, *owners):
        answer = await real(request, *owners)
        runner._runs.pop("r-alice")
        runner._runs["r-bob"].name = "r-alice"
        return answer

    monkeypatch.setattr(sic, "own_target_refusal", then_deleted)
    req = _tr_request(
        _tr_state(runner),
        "PATCH",
        "/api/taskrunner/x/tasks/0",
        {"task_id": "r-alice", "index": "0"},
        {"title": "t"},
        "internal",
        ALICE,
    )
    resp = await tr.api_taskrunner_update_task(req)
    assert (resp.status, _body(resp)["code"]) == (404, "task_not_found")
    runner.update_task.assert_not_awaited()
    assert [(r["caller"], r["outcome"]) for r in rows][-1] == (ALICE, "denied")


async def test_scoped_status_names_only_a_visible_runs_agent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tr, "runs_the_bell_leads_to", lambda state, runs: set())
    runner = _tr_runner(tmp_path)
    runner.status = MagicMock(
        return_value={
            "agent": "alice-agent",
            "runs": [{"task_id": "r-alice", "source": "mcp", "agent": "alice-agent"}],
        }
    )
    req = _tr_request(_tr_state(runner), "GET", "/api/taskrunner", {}, None, "internal", BOB)
    body = _body(await tr.api_taskrunner_status(req))
    assert (body["runs"], body["agent"]) == ([], "")


async def test_deny_start_naming_a_session_nothing_attests(tmp_path) -> None:
    """A bare ``X-Session-Key`` does not file a run under that chat."""
    runner = _tr_runner(tmp_path)
    req = _tr_request(
        _tr_state(runner),
        "POST",
        "/api/taskrunner",
        {},
        {"spec": "__inline__:x"},
        "unattested",
        ALICE,
    )
    resp = await tr.api_taskrunner_start(req)
    assert (resp.status, _body(resp)["code"]) == (409, "member_identity_unavailable")
    runner.start_background.assert_not_awaited()


@pytest.mark.parametrize("kind,session", [("internal", ALICE), ("host", "")])
async def test_legit_start_by_task_run_tool_or_host_cli(
    tmp_path, monkeypatch, _placement, kind, session
) -> None:
    """The ``task_run`` tool (attested own key) and a host CLI naming no session still start."""
    monkeypatch.setattr(tr, "_task_runner_disabled", AsyncMock(return_value=None))
    _placement.on_host = kind == "host"
    runner = _tr_runner(tmp_path)
    req = _tr_request(
        _tr_state(runner),
        "POST",
        "/api/taskrunner",
        {},
        {"spec": "__inline__:x"},
        "internal",
        session,
    )
    resp = await tr.api_taskrunner_start(req)
    assert resp.status == 200, _body(resp)
    assert runner.start_background.await_args.kwargs["session_key"] == session


# ── the helper itself ──


def _bare(kind: str, session: str = "", app: str | None = None) -> web.Request:
    req = make_mocked_request(
        "POST", "/x", headers={"X-Session-Key": session} if session else {}, app=web.Application()
    )
    if kind == "owner":
        req["app"] = ""
        req["internal_auth"] = False
        return req
    return _caller(req, kind, session)


@pytest.mark.parametrize(
    "owners,session,allowed",
    [
        ((ALICE,), ALICE, True),
        ((BOB,), ALICE, False),
        (("",), ALICE, False),
        ((), ALICE, False),
        (("cron:j1",), "cron:j1:run9", True),
        (("cron:j1:run2",), "cron:j1", True),
        (("cron:j1",), "cron:j2", False),
        (("dashboard:alice:x",), ALICE, False),
    ],
)
async def test_own_target_refusal_table(owners, session, allowed) -> None:
    refusal = await sic.own_target_refusal(_bare("internal", session), *owners)
    assert (refusal is None) is allowed


@pytest.mark.parametrize("kind", ["owner", "app"])
async def test_own_target_refusal_leaves_owner_and_app_alone(kind) -> None:
    assert await sic.own_target_refusal(_bare(kind, BOB), ALICE) is None


async def test_own_target_refusal_is_off_on_windows(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "win32")
    assert await sic.own_target_refusal(_bare("internal", BOB), ALICE) is None


async def test_scoped_status_names_the_latest_visible_runs_agent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tr, "runs_the_bell_leads_to", lambda state, runs: set())
    runner = _tr_runner(tmp_path)
    runner._run_session_keys = {"r-alice": BOB, "r-bob": BOB}
    runner.status = MagicMock(
        return_value={
            "agent": "x",
            "runs": [
                {"task_id": "r-alice", "source": "mcp", "agent": "older", "started_at": 0},
                {"task_id": "r-bob", "source": "mcp", "agent": "newer", "started_at": 0},
            ],
        }
    )
    req = _tr_request(_tr_state(runner), "GET", "/api/taskrunner", {}, None, "internal", BOB)
    assert _body(await tr.api_taskrunner_status(req))["agent"] == "newer"


async def test_a_replaced_refine_no_longer_owns_the_shared_fields() -> None:
    """A refine whose replacement was installed leaves status, text and broadcast to it."""
    import asyncio

    state = SimpleNamespace(_refine_task=None)
    seen: list[bool] = []

    async def refine() -> None:
        seen.append(tr._refine_owns_state(state))
        state._refine_task = MagicMock()  # the replacement
        seen.append(tr._refine_owns_state(state))

    task = asyncio.ensure_future(refine())
    state._refine_task = task
    await task
    assert seen == [True, False]
    assert tr._refine_owns_state(SimpleNamespace(_refine_task=None))
