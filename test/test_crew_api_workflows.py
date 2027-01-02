"""``/v1/crew/workflows/runs``: list, start, read and cancel saved-workflow runs.

Three layers. Token auth is driven with the app credential a real local
authorization issued, to show which credentials reach the handlers. The handlers are
then called with exactly what token auth published, on a real run registry whose runs
a small service starts. The library's "apps may run" tick and the service's gate on it
are tested on a real library and on ``WorkflowService.start_definition`` itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from taskrunner_helpers import _make_mock_sessions
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture
from yaml_helpers import load_yaml_file

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import crew_api_response_cancel
from kiro_crew.dashboard import crew_api_workflows as cw
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_errors import contract_error
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.testing.wait import await_until
from kiro_crew.workflow_memory import TaskSnapshotError
from kiro_crew.workflows.library import (
    APPS_ALLOWED_KEY,
    BuiltinWorkflowError,
    WorkflowDefinitionLibrary,
    apps_may_run,
)
from kiro_crew.workflows.registry import RunHandle, RunRegistry
from kiro_crew.workflows.service import WorkflowService

audit, clock, store = kit.audit, kit.clock, kit.store
#: The judgement itself, which ``published_credential_holds`` replaces in this module.
_JUDGE = crew_api_auth.credential_refusal
#: The grant's own check, which ``world`` replaces.
_GRANT_WORKS = cw._grant_works

OWNER = "U_HOST_OWNER"
SCOPE = "workflows:run"
ENTITLEMENT = "workflows.run"
KEYS = (cw.LIST_KEY, cw.START_KEY, cw.READ_KEY, cw.CANCEL_KEY)
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = load_yaml_file(_SPEC / "components.yaml")["components"]


class _Service:
    """The parts of ``WorkflowService`` the routes call, on a real registry.

    ``start_definition`` starts a run that waits until the test ends it, and honours
    *allowed*: the refs an app may start, as ``library.apps_may_run`` would judge.
    """

    def __init__(self, allowed: set[str]) -> None:
        self.registry = RunRegistry()
        self.allowed = allowed
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._seq = 0
        self.release = asyncio.Event()

    async def start_definition(self, workflow_ref: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((workflow_ref, kwargs))
        if workflow_ref == "missing" or (
            kwargs.get("apps_only") and workflow_ref not in self.allowed
        ):
            return {"error": "no such saved workflow", "not_found": True}
        self._seq += 1
        run_id = f"wf_{self._seq:06d}"
        if kwargs.get("before_start") is not None:
            await kwargs["before_start"](run_id)
        handle = RunHandle(
            run_id=run_id,
            name=workflow_ref,
            workflow_slug=workflow_ref,
            execution_context=kwargs.get("execution_context"),
        )

        async def drive() -> None:
            try:
                await self.release.wait()
                handle.result = {"answer": 42}
                handle.status = "finished"
            except asyncio.CancelledError:
                handle.status = "cancelled"
                handle.error = "cancelled"

        handle.task = asyncio.ensure_future(drive())
        await self.registry.register_async(handle, persist=False)
        return {"run_id": run_id}

    async def cancel(self, run_id: str) -> bool:
        return await self.registry.cancel(run_id)


@pytest.fixture
def world(tmp_path: Path, monkeypatch):
    seen = SimpleNamespace(
        audit=Mock(spec=["log_api_access"]),
        idem=idempotency.IdempotencyStore(directory=tmp_path / "idem"),
        svc=_Service({"nightly"}),
    )
    seen.state = SimpleNamespace(owner_id=OWNER, _slots={}, workflow_service=seen.svc)
    monkeypatch.setattr(cw, "sel", lambda: seen.audit)
    # Which grants still work, as the local authorization record says; tests end one.
    seen.ended: set[str] = set()
    monkeypatch.setattr(cw, "_grant_works", lambda grant_id: grant_id not in seen.ended)
    yield seen
    seen.svc.release.set()


def _grant(store: la.LocalAuthorization, clock, entitlements: list[str] | None) -> dict:
    """The tokens of a grant whose app asked for ``workflows:run`` with its entitlement."""
    ask = {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Flowy",
        "redirect_uri": kit.REDIRECT,
        "scope": f"{SCOPE} conversations:read",
        "entitlements": ENTITLEMENT,
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(request_id, True, None, entitlements=entitlements, caller=OWNER)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(kit.CLIENT, code, kit.REDIRECT, kit.VERIFIER, kit.ISSUER)


def _request(
    world,
    method: str,
    path: str,
    body: Any = None,
    *,
    match: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> web.Request:
    app = web.Application()
    app["state"] = world.state
    app[idempotency.STORE_KEY] = world.idem
    sent = dict(headers or {})
    data = b""
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        sent["Content-Length"] = str(len(data))
    request = make_mocked_request(method, path, headers=sent, app=app, match_info=match or {})
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


class _Credential:
    """A verified credential as token auth publishes it, for a second grant."""

    def __init__(self, grant_id: str) -> None:
        self.grant_id = grant_id
        self.scopes = frozenset({SCOPE})
        self.entitlements = frozenset({ENTITLEMENT})


def _as_app(request: web.Request, credential: Any) -> web.Request:
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


def _app_credential(store, clock) -> Any:
    tokens = _grant(store, clock, [ENTITLEMENT])
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    return credential


async def _call(handler, request: web.Request) -> tuple[int, Any]:
    response = await handler(request)
    assert response.headers["X-Request-Id"].startswith("req_")
    # The spec's ``x-crew-not-served-yet`` names the quota headers: none is sent.
    assert not [name for name in response.headers if name.lower().startswith("x-crew-quota")]
    return response.status, json.loads(response.body)


def _run(body: Any) -> None:
    Draft202012Validator(
        {"$ref": "#/components/schemas/WorkflowRun", "components": _COMPONENTS}
    ).validate(body)


async def _start(world, body: dict, credential: Any = None, headers=None) -> tuple[int, Any]:
    request = _request(world, "POST", cw.PATH, body, headers=headers)
    if credential is not None:
        _as_app(request, credential)
    return await _call(cw.api_workflow_runs_start, request)


# ── token auth: which credentials reach the handlers ─────────────────────────


def test_the_routes_serve_an_app_under_their_own_rows() -> None:
    app = web.Application()
    crew_api.register(app)
    served = {(r.method, r.resource.canonical) for r in app.router.routes()}
    for key in KEYS:
        assert key in crew_api_auth.APP_SERVED_ROUTES
        assert key in served
        assert ROUTES[key].scopes == frozenset({SCOPE})
        assert ROUTES[key].entitlements == (ENTITLEMENT,)
        assert route_access.ROUTES[key].tier == route_access.PREVIEW
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[cw.PATH] == cw.START_OPERATION


@pytest.mark.asyncio
async def test_token_auth_admits_an_app_given_the_entitlement(store, clock, audit) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    resp, request, ran = await kit._send(
        path=cw.PATH, method="GET", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)
    assert kit._published(request)[CREDENTIAL_KEY].grant_id == tokens["grant_id"]


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_not_given_the_entitlement(store, clock, audit) -> None:
    tokens = _grant(store, clock, None)
    resp, _request_seen, ran = await kit._send(
        path=cw.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (403, False)
    assert kit._error(resp)["code"] == "entitlement_required"


# ── grant admission: real local authorization, without the world stand-in ──────


def test_grant_works_accepts_an_active_grant(store, clock) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    assert cw._grant_works(tokens["grant_id"]) is True


def test_grant_works_refuses_a_paused_grant(store, clock) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    grant_id = tokens["grant_id"]
    assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None
    # A pause preserves working tokens, not permission to start another run.
    assert store.works_now(grant_id) is True
    assert cw._grant_works(grant_id) is False


def test_grant_works_refuses_a_revoked_grant(store, clock) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    grant_id = tokens["grant_id"]
    assert store.revoke_grant(grant_id, caller=OWNER) is True
    assert cw._grant_works(grant_id) is False


# ── ids ──────────────────────────────────────────────────────────────────────


def test_a_public_id_is_the_run_number_under_wfr() -> None:
    assert cw.public_id("wf_000042") == "wfr_000042"
    assert cw.service_id("wfr_000042") == "wf_000042"
    for other in ("wf_000042", "wfr_", "wfr_12a", "wfr_../x", "", "wfr_" + "1" * 19):
        assert cw.service_id(other) is None


# ── start, read, list, cancel ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_starts_an_allowed_workflow_and_its_run_carries_the_grant(
    store, clock, world
) -> None:
    credential = _app_credential(store, clock)
    status, body = await _start(
        world, {"workflow": "nightly", "args": {"day": 1}, "input": "go"}, credential
    )
    assert status == 202, body
    _run(body)
    assert (body["status"], body["workflow"]) == ("running", "nightly")
    assert body["id"].startswith("wfr_") and body["finished_at"] is None
    ref, kwargs = world.svc.calls[0]
    assert ref == "nightly"
    assert "created_by_grant" not in kwargs
    assert kwargs["apps_only"] is True
    assert kwargs["budget_total"] is None
    assert (kwargs["args"], kwargs["input_text"]) == ({"day": 1}, "go")
    # An app's run keeps its identity for step confinement and reads and writes no memory.
    execution = kwargs["execution_context"]
    app = f"local-grant:{credential.grant_id}"
    assert execution.app == app
    assert execution.memory_mode == "temporary"

    from kiro_crew.apps.app_workflows import STEP_SESSION_PREFIXES, run_app, step_session_app
    from kiro_crew.dashboard.token_auth_callers import derive_caller_app
    from kiro_crew.workflow_memory import inherited_step_agent

    handle = world.svc.registry.handles()[0]
    assert run_app(handle) == app
    assert inherited_step_agent(execution) == ""
    for prefix in STEP_SESSION_PREFIXES:
        key = f"{prefix}{handle.run_id}:0"
        assert step_session_app(world.svc, key) == app
        assert derive_caller_app(None, key, workflow_runs=world.svc.registry) == app
    restored = RunHandle.from_store_json(handle.to_store_json())
    assert run_app(restored) == app
    assert restored.execution_context.memory_mode == "temporary"


@pytest.mark.parametrize("memory", ["read", "read_write", "none", None, "bogus"])
@pytest.mark.asyncio
async def test_an_app_run_never_reads_or_writes_memory(
    store, clock, world, monkeypatch, memory
) -> None:
    credential = _app_credential(store, clock)
    real = store._working_grant

    def with_memory(grant_id: str) -> dict | None:
        grant = real(grant_id)
        if grant is None:
            return None
        grant = {key: value for key, value in grant.items() if key != "memory"}
        return grant if memory is None else {**grant, "memory": memory}

    monkeypatch.setattr(store, "_working_grant", with_memory)
    status, body = await _start(world, {"workflow": "nightly"}, credential)
    assert status == 202, body
    assert world.svc.calls[0][1]["execution_context"].memory_mode == "temporary"
    assert not world.svc.registry.handles()[0].allows_persistence


@pytest.mark.asyncio
async def test_an_app_gets_404_for_a_workflow_the_owner_did_not_allow(store, clock, world) -> None:
    credential = _app_credential(store, clock)
    status, body = await _start(world, {"workflow": "private"}, credential)
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert world.svc.registry.handles() == []


@pytest.mark.asyncio
async def test_the_owner_starts_any_saved_workflow_as_no_grant(world) -> None:
    status, body = await _start(world, {"workflow": "private"})
    assert status == 202, body
    _ref, kwargs = world.svc.calls[0]
    assert "created_by_grant" not in kwargs
    assert kwargs["execution_context"] is None
    assert kwargs["apps_only"] is False
    assert kwargs["budget_total"] is None


@pytest.mark.asyncio
async def test_owner_start_with_task_runner_off_is_409_app_disabled(world, monkeypatch) -> None:
    message = "Turn on Task Runner in Library to start this workflow."
    start = AsyncMock(return_value={"error": message, "app_disabled": True})
    monkeypatch.setattr(world.svc, "start_definition", start)
    status, body = await _start(world, {"workflow": "task-plan"})
    assert (status, body["error"]["code"]) == (409, "app_disabled")
    assert body["error"]["message"] == message
    assert start.await_args.kwargs["apps_only"] is False
    assert world.svc.registry.handles() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        {"error": "task runner is not available for this workflow", "unavailable": True},
        # WorkflowService.start while the gateway drains.
        {"error": "gateway admission is closed", "admission_closed": True},
        # workflow_memory.admission_errors on a refused run id or memory binding.
        {
            "ok": False,
            "error": "Workflow run identity could not be allocated: x",
            "code": "workflow_allocator_unavailable",
            "admission_rejected": True,
        },
        {
            "ok": False,
            "error": "Workflow memory is unavailable",
            "code": "workflow_memory_unavailable",
            "admission_rejected": True,
        },
    ],
    ids=["unavailable", "admission_closed", "allocator", "memory"],
)
async def test_a_start_the_instance_refuses_is_503_instance_unavailable(
    world, monkeypatch, refusal
) -> None:
    monkeypatch.setattr(world.svc, "start_definition", AsyncMock(return_value=dict(refusal)))
    status, body = await _start(world, {"workflow": "nightly"})
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert world.svc.registry.handles() == []


@pytest.mark.asyncio
async def test_a_saved_workflow_that_cannot_start_is_400_naming_the_workflow(
    world, monkeypatch
) -> None:
    refusal = {"error": "line 1: syntax error", "errors": ["line 1: syntax error"]}
    monkeypatch.setattr(world.svc, "start_definition", AsyncMock(return_value=refusal))
    status, body = await _start(world, {"workflow": "nightly"})
    assert status == 400
    assert (body["error"]["code"], body["error"]["param"]) == ("invalid_request", "workflow")
    assert world.svc.registry.handles() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "param"),
    [
        ({}, "workflow"),
        ({"workflow": ""}, "workflow"),
        ({"workflow": 3}, "workflow"),
        ({"workflow": "nightly", "args": []}, "args"),
        ({"workflow": "nightly", "input": 1}, "input"),
        ({"workflow": "nightly", "source": "print(1)"}, "source"),
        ({"workflow": "nightly", "intent": "do it"}, "intent"),
    ],
)
async def test_a_body_the_contract_does_not_allow_is_400_naming_the_field(
    world, body, param
) -> None:
    status, answer = await _start(world, body)
    assert status == 400
    assert (answer["error"]["code"], answer["error"]["param"]) == ("invalid_request", param)
    assert world.svc.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("as_app", [False, True], ids=["owner", "app"])
@pytest.mark.parametrize("budget", [1, 1000, 0, -1, True, False, None, 1.5, "", [], {}])
async def test_budget_total_is_not_served_for_any_value(
    store, clock, world, as_app, budget
) -> None:
    credential = _app_credential(store, clock) if as_app else None
    status, answer = await _start(
        world, {"workflow": "nightly", "budget_total": budget}, credential
    )
    assert status == 400
    assert (answer["error"]["code"], answer["error"]["param"]) == (
        "invalid_request",
        "budget_total",
    )
    assert "not served yet" in answer["error"]["message"]
    assert world.svc.calls == []
    assert world.svc.registry.handles() == []


@pytest.mark.asyncio
async def test_a_retry_with_the_same_idempotency_key_starts_one_run(world) -> None:
    headers = {"Idempotency-Key": "k-1"}
    first = await _start(world, {"workflow": "nightly"}, headers=headers)
    second = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert first == second
    assert len(world.svc.registry.handles()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("result_size", [16, idempotency.MAX_BODY_BYTES + 1])
async def test_a_finished_start_omits_result_and_retries_start_one_run(
    world, monkeypatch, result_size
) -> None:
    original = world.svc.start_definition
    result = {"answer": "x" * result_size}
    world.svc.release.set()

    async def finished_before_answer(*args, **kwargs):
        out = await original(*args, **kwargs)
        handle = world.svc.registry.get(out["run_id"])
        await handle.task
        handle.result = result
        return out

    monkeypatch.setattr(world.svc, "start_definition", finished_before_answer)
    headers = {"Idempotency-Key": "finished-run"}
    first = await _start(world, {"workflow": "nightly"}, headers=headers)
    second = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert first == second
    assert len(world.svc.calls) == len(world.svc.registry.handles()) == 1
    status, body = first
    assert (status, body["status"]) == (202, "finished")
    _run(body)
    assert "result" not in body
    status, read = await _call(
        cw.api_workflow_run_read,
        _request(world, "GET", cw.ITEM_PATH, match={"run_id": body["id"]}),
    )
    assert (status, read["result"]) == (200, result)


@pytest.mark.asyncio
async def test_an_app_reads_lists_and_cancels_only_its_own_runs(store, clock, world) -> None:
    mine = _app_credential(store, clock)
    other = _Credential("lg_other")
    _s, own_run = await _start(world, {"workflow": "nightly"}, mine)
    _s, owner_run = await _start(world, {"workflow": "nightly"})
    _s, other_run = await _start(world, {"workflow": "nightly"}, other)

    def item(method: str, path: str, run: str) -> web.Request:
        return _as_app(_request(world, method, path, match={"run_id": run}), mine)

    status, body = await _call(cw.api_workflow_run_read, item("GET", cw.ITEM_PATH, own_run["id"]))
    assert (status, body["id"]) == (200, own_run["id"])
    for run in (owner_run["id"], other_run["id"], "wfr_999999", "nightly"):
        status, body = await _call(cw.api_workflow_run_read, item("GET", cw.ITEM_PATH, run))
        assert (status, body["error"]["code"]) == (404, "not_found")
        status, body = await _call(cw.api_workflow_run_cancel, item("POST", cw.CANCEL_PATH, run))
        assert (status, body["error"]["code"]) == (404, "not_found")
    status, body = await _call(
        cw.api_workflow_runs_list, _as_app(_request(world, "GET", cw.PATH), mine)
    )
    assert status == 200
    assert [row["id"] for row in body["data"]] == [own_run["id"]]
    # The owner lists every run, newest first.
    status, body = await _call(cw.api_workflow_runs_list, _request(world, "GET", cw.PATH))
    assert [row["id"] for row in body["data"]] == [other_run["id"], owner_run["id"], own_run["id"]]
    # Cancel ends the app's own run and answers it cancelled; a second cancel agrees.
    for _ in range(2):
        status, body = await _call(
            cw.api_workflow_run_cancel, item("POST", cw.CANCEL_PATH, own_run["id"])
        )
        assert (status, body["status"]) == (200, "cancelled")
        _run(body)
    statuses = {h.run_id: h.status for h in world.svc.registry.handles()}
    assert sorted(statuses.values()) == ["cancelled", "running", "running"]


@pytest.mark.asyncio
async def test_a_finished_run_carries_its_result(world) -> None:
    _s, started = await _start(world, {"workflow": "nightly"})
    world.svc.release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    status, body = await _call(
        cw.api_workflow_run_read,
        _request(world, "GET", cw.ITEM_PATH, match={"run_id": started["id"]}),
    )
    assert status == 200
    _run(body)
    assert (body["status"], body["result"], body["error"]) == ("finished", {"answer": 42}, None)


@pytest.mark.asyncio
async def test_a_list_row_carries_no_result_and_the_read_does(world) -> None:
    _s, started = await _start(world, {"workflow": "nightly"})
    world.svc.release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    status, listed = await _call(cw.api_workflow_runs_list, _request(world, "GET", cw.PATH))
    assert status == 200
    [row] = listed["data"]
    _run(row)
    assert (row["id"], row["status"]) == (started["id"], "finished")
    assert "result" not in row
    status, body = await _call(
        cw.api_workflow_run_read,
        _request(world, "GET", cw.ITEM_PATH, match={"run_id": started["id"]}),
    )
    assert (status, body["result"]) == (200, {"answer": 42})


@pytest.mark.asyncio
async def test_every_answer_is_redacted_off_the_event_loop(world, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import workflows as handlers

    loop_thread = threading.get_ident()
    threads: set[int] = set()
    original = handlers._redact_obj

    def spy(obj: Any) -> Any:
        threads.add(threading.get_ident())
        # The module's own recursion comes back through here, so a nested string counts.
        return "[redacted]" if obj == "plain-secret" else original(obj)

    monkeypatch.setattr(handlers, "_redact_obj", spy)

    def item(method: str, path: str, run: str) -> web.Request:
        return _request(world, method, path, match={"run_id": run})

    status, started = await _start(world, {"workflow": "nightly"})
    assert status == 202 and threads
    handle = world.svc.registry.get(cw.service_id(started["id"]))
    world.svc.release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    handle.result = {"token": "plain-secret"}
    status, body = await _call(cw.api_workflow_run_read, item("GET", cw.ITEM_PATH, started["id"]))
    assert (status, body["result"]) == (200, {"token": "[redacted]"})
    status, body = await _call(
        cw.api_workflow_run_cancel, item("POST", cw.CANCEL_PATH, started["id"])
    )
    assert (status, body["result"]) == (200, {"token": "[redacted]"})
    status, _body = await _call(cw.api_workflow_runs_list, _request(world, "GET", cw.PATH))
    assert status == 200
    assert loop_thread not in threads


@pytest.mark.asyncio
async def test_a_list_pages_by_id(world) -> None:
    for _ in range(3):
        await _start(world, {"workflow": "nightly"})
    request = _request(world, "GET", cw.PATH)
    request = make_mocked_request("GET", cw.PATH + "?limit=2", app=request.app, headers={})
    request["app"], request["user"] = "", OWNER
    status, first = await _call(cw.api_workflow_runs_list, request)
    assert (status, len(first["data"]), first["has_more"]) == (200, 2, True)
    request = make_mocked_request(
        "GET", f"{cw.PATH}?after={first['last_id']}", app=request.app, headers={}
    )
    request["app"], request["user"] = "", OWNER
    status, rest = await _call(cw.api_workflow_runs_list, request)
    assert (len(rest["data"]), rest["has_more"]) == (1, False)


@pytest.mark.asyncio
async def test_an_ended_grant_has_its_running_runs_cancelled(store, clock, world) -> None:
    credential = _app_credential(store, clock)
    _s, run = await _start(world, {"workflow": "nightly"}, credential)
    _s, owner_run = await _start(world, {"workflow": "nightly"})
    assert cw.running_grants(world.state) == {credential.grant_id}
    request = _request(world, "POST", "/x")
    assert await crew_api_response_cancel.stop_turns_of_grant(request, credential.grant_id) == 1
    statuses = {cw.public_id(h.run_id): h.status for h in world.svc.registry.handles()}
    assert statuses == {run["id"]: "cancelled", owner_run["id"]: "running"}


# ── the run keeps its grant across a restart ─────────────────────────────────


def test_a_stored_run_keeps_the_grant_that_started_it() -> None:
    """The grant is read from the run's execution context alone, across a restart."""
    from kiro_crew.workflow_memory import capture_execution

    execution = replace(capture_execution(), app="local-grant:lg_1")
    handle = RunHandle(run_id="wf_000001", name="n", execution_context=execution)
    stored = handle.to_store_json()
    assert "created_by_grant" not in stored
    assert cw._run_grant(RunHandle.from_store_json(stored)) == "lg_1"
    # A run of no app, of an installed App, or with no execution context has no grant.
    for app in ("", "my-app"):
        other = RunHandle(
            run_id="wf_000002", name="n", execution_context=replace(execution, app=app)
        )
        assert cw._run_grant(RunHandle.from_store_json(other.to_store_json())) == ""
    assert cw._run_grant(RunHandle(run_id="wf_000003", name="n")) == ""


# ── the owner's tick in the library ──────────────────────────────────────────

_SOURCE = 'META = {"name": "Nightly"}\n\nasync def workflow(ctx):\n    return 1\n'


def test_the_tick_allows_the_current_revision_only(tmp_path: Path) -> None:
    library = WorkflowDefinitionLibrary(tmp_path)
    created = library.create(source=_SOURCE, name="Nightly")
    assert not apps_may_run(library.get(created["id"]))
    ticked = library.set_apps_allowed(created["slug"], True)
    assert ticked is not None and ticked[APPS_ALLOWED_KEY] == 1
    assert apps_may_run(library.get(created["id"]))
    # A new revision is not allowed until the owner ticks again.
    library.update(created["id"], source=_SOURCE + "\n", expected_revision=1)
    assert not apps_may_run(library.get(created["id"]))
    library.set_apps_allowed(created["id"], True)
    assert apps_may_run(library.get(created["id"]))
    untick = library.set_apps_allowed(created["id"], False)
    assert untick is not None and APPS_ALLOWED_KEY not in untick
    assert not apps_may_run(library.get(created["id"]))
    assert library.set_apps_allowed("missing", True) is None


def test_a_task_plan_or_a_builtin_cannot_be_ticked(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "builtins"
    builtin_dir.mkdir()
    (builtin_dir / "hello.py").write_text(_SOURCE, encoding="utf-8")
    library = WorkflowDefinitionLibrary(tmp_path / "home", builtin_dir=builtin_dir)
    plan = library.create(source="steps: []\n", name="Plan", source_format="task-plan")
    with pytest.raises(ValueError):
        library.set_apps_allowed(plan["id"], True)
    builtin = library.get("builtin:hello")
    assert builtin is not None and builtin["builtin"] is True
    with pytest.raises(BuiltinWorkflowError):
        library.set_apps_allowed("hello", True)
    assert not apps_may_run({**builtin, APPS_ALLOWED_KEY: builtin["revision"]})
    assert not apps_may_run({"format": "task-plan", "revision": 1, APPS_ALLOWED_KEY: 1})
    assert not apps_may_run({"format": "python", "revision": 1, APPS_ALLOWED_KEY: True})


# ── the service judges the tick on the read that runs ────────────────────────


@pytest.mark.asyncio
async def test_start_definition_starts_an_app_run_only_when_the_revision_is_allowed() -> None:
    from kiro_crew.workflow_memory import capture_execution

    svc = WorkflowService.__new__(WorkflowService)
    svc._context_builder = None
    svc._task_runner = None
    svc._session_port = None
    definition = {
        "id": "wfd_1",
        "slug": "nightly",
        "revision": 2,
        "format": "python",
        "source": _SOURCE,
        "content_hash": hashlib.sha256(_SOURCE.encode("utf-8")).hexdigest(),
        APPS_ALLOWED_KEY: 1,
    }
    svc.get_definition = lambda ref: dict(definition)
    svc.start = AsyncMock(return_value={"run_id": "wf_000001", "name": "Nightly"})
    owner = capture_execution().with_mode("incognito")
    execution = replace(owner, app="local-grant:lg_1").with_mode("temporary")
    out = await svc.start_definition("nightly", execution_context=execution, apps_only=True)
    assert out.get("not_found") is True
    svc.start.assert_not_awaited()
    definition[APPS_ALLOWED_KEY] = 2
    out = await svc.start_definition("nightly", execution_context=execution, apps_only=True)
    assert out["run_id"] == "wf_000001"
    assert svc.start.await_args.kwargs["execution_context"].app == "local-grant:lg_1"
    assert "created_by_grant" not in svc.start.await_args.kwargs
    # Any start that is not an app's needs no tick, an app-named context included.
    definition.pop(APPS_ALLOWED_KEY)
    out = await svc.start_definition("nightly", execution_context=owner)
    assert out["run_id"] == "wf_000001"
    out = await svc.start_definition("nightly", execution_context=execution)
    assert out["run_id"] == "wf_000001"


# ── the owner's route that sets the tick ─────────────────────────────────────


class _Library:
    """``WorkflowService.set_definition_apps_allowed`` on a real library."""

    def __init__(self, library: WorkflowDefinitionLibrary) -> None:
        self.library = library

    def set_definition_apps_allowed(self, ref, allowed, *, expected_id=None, **kwargs):
        from kiro_crew.workflows.service import WorkflowService as _Svc

        holder = SimpleNamespace(
            _definition_lock=threading.Lock(), _definition_library=self.library
        )
        return _Svc.set_definition_apps_allowed(
            holder, ref, allowed, expected_id=expected_id, **kwargs
        )


async def _put_apps(
    tmp_path: Path,
    monkeypatch,
    *,
    app_name: str,
    body: Any,
    ref: str,
    revised: bool = False,
    user: str = "owner-user",
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import workflows as handlers

    monkeypatch.setattr(handlers, "_audit_authorization", lambda *a, **k: None)
    library = WorkflowDefinitionLibrary(tmp_path)
    created = library.create(source=_SOURCE, name="Nightly")
    if revised:
        # Someone saves revision 2 after the owner's page showed revision 1.
        library.update(created["id"], source=_SOURCE + "\n", expected_revision=1)

    @web.middleware
    async def identity(request, handler):
        request["user"] = user
        request["app"] = app_name
        request["is_dashboard_user"] = app_name == ""
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = SimpleNamespace(workflow_service=_Library(library), owner_id="owner-user")
    app.router.add_put(
        "/api/workflows/definitions/{workflow_ref}/apps", handlers.api_workflow_definition_apps
    )
    async with TestClient(TestServer(app)) as client:
        target = created["slug"] if ref == "" else ref
        resp = await client.put(f"/api/workflows/definitions/{target}/apps", json=body)
        return resp.status, await resp.json(), library, created


@pytest.mark.asyncio
async def test_the_owner_allows_apps_to_run_a_saved_workflow(tmp_path, monkeypatch) -> None:
    status, body, library, created = await _put_apps(
        tmp_path, monkeypatch, app_name="", body={"allowed": True}, ref=""
    )
    assert status == 200, body
    assert body["definition"][APPS_ALLOWED_KEY] == 1
    assert apps_may_run(library.get(created["id"]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("app_name", "body", "ref", "status"),
    [
        ("local-grant:lg_1", {"allowed": True}, "", 403),
        ("", {"allowed": "yes"}, "", 400),
        ("", {"allowed": True}, "missing", 404),
        ("", {"allowed": True, "expected_revision": "1"}, "", 400),
        ("", {"allowed": True, "expected_revision": True}, "", 400),
        ("", {"allowed": True, "expected_revision": 0}, "", 400),
    ],
    ids=["app-refused", "not-a-bool", "unknown", "rev-text", "rev-bool", "rev-zero"],
)
async def test_the_apps_route_refuses_what_it_must(
    tmp_path, monkeypatch, app_name, body, ref, status
) -> None:
    got, _body, library, created = await _put_apps(
        tmp_path, monkeypatch, app_name=app_name, body=body, ref=ref
    )
    assert got == status
    assert not apps_may_run(library.get(created["id"]))


@pytest.mark.asyncio
async def test_each_caller_has_its_own_admission_session(store, clock, world, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import workflows as handlers

    seen: list[str | None] = []
    real = handlers._start_admitted

    async def spy(request, svc, body, start, *, session_key=None, request_key=True):
        seen.append(session_key)
        return await real(
            request, svc, body, start, session_key=session_key, request_key=request_key
        )

    monkeypatch.setattr(handlers, "_start_admitted", spy)
    credential = _app_credential(store, clock)
    await _start(world, {"workflow": "nightly"}, credential)
    await _start(world, {"workflow": "nightly"})
    assert seen == [
        f"{cw.ADMISSION_SESSION}:{credential.grant_id}",
        f"{cw.ADMISSION_SESSION}:owner",
    ]


@pytest.mark.asyncio
async def test_the_admission_is_not_keyed_on_the_clients_idempotency_key(
    world, monkeypatch
) -> None:
    # ``run_once`` de-duplicates retries; an admission keyed on the same client key
    # would answer a retry of a failed start with the dashboard's replay body.
    from kiro_crew.shared_crew import admission_entry

    seen: list[bool] = []
    real = admission_entry.admit_background_run

    async def spy(request, **kwargs):
        seen.append(kwargs.get("request_key", True))
        return await real(request, **kwargs)

    monkeypatch.setattr(admission_entry, "admit_background_run", spy)
    status, _body = await _start(world, {"workflow": "nightly"}, headers={"Idempotency-Key": "k-2"})
    assert status == 202
    assert seen == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 202])
async def test_a_dashboard_2xx_from_the_admission_is_never_served(
    world, monkeypatch, status
) -> None:
    from kiro_crew.dashboard.handlers import workflows as handlers

    replay = web.json_response({"ok": True, "replayed": True}, status=status)
    monkeypatch.setattr(handlers, "_start_admitted", AsyncMock(return_value=replay))
    got, body = await _start(world, {"workflow": "nightly"})
    assert (got, body["error"]["code"]) == (503, "instance_unavailable")
    assert "replayed" not in body


@pytest.mark.asyncio
async def test_an_ended_grant_cancels_all_its_runs_in_one_wait(store, clock, world) -> None:
    credential = _app_credential(store, clock)
    for _ in range(3):
        await _start(world, {"workflow": "nightly"}, credential)
    count, ending = await cw.cancel_runs_of_grant(world.state, credential.grant_id)
    assert count == 3
    await cw.settle(ending)
    assert {h.status for h in world.svc.registry.handles()} == {"cancelled"}


@pytest.mark.asyncio
async def test_the_ended_grant_sweep_cancels_the_app_run_and_not_the_owners(
    store, clock, world
) -> None:
    credential = _app_credential(store, clock)
    _s, run = await _start(world, {"workflow": "nightly"}, credential)
    _s, owner_run = await _start(world, {"workflow": "nightly"})
    # The grant ends without the owner's revoke, as when the app gives it up.
    assert store.revoke_grant(credential.grant_id, caller=OWNER) is True
    assert await crew_api_response_cancel.stop_ended_grant_turns(world.state) == 1
    statuses = {cw.public_id(h.run_id): h.status for h in world.svc.registry.handles()}
    assert statuses == {run["id"]: "cancelled", owner_run["id"]: "running"}


@pytest.mark.asyncio
async def test_a_grant_that_ended_while_the_body_was_read_starts_no_run(
    store, clock, world
) -> None:
    credential = _app_credential(store, clock)
    world.ended.add(credential.grant_id)
    status, body = await _start(world, {"workflow": "nightly"}, credential)
    assert (status, body["error"]["code"]) == (401, "token_revoked")
    assert world.svc.calls == [] and world.svc.registry.handles() == []


@pytest.mark.asyncio
async def test_a_grant_that_ended_while_the_run_started_has_that_run_cancelled(
    store, clock, world, monkeypatch
) -> None:
    credential = _app_credential(store, clock)
    real = world.svc.start_definition

    async def ends_the_grant_meanwhile(ref, **kwargs):
        out = await real(ref, **kwargs)
        world.ended.add(credential.grant_id)
        return out

    monkeypatch.setattr(world.svc, "start_definition", ends_the_grant_meanwhile)
    status, body = await _start(world, {"workflow": "nightly"}, credential)
    _run(body)
    assert (status, body["status"], body["error"]) == (202, "cancelled", None)
    assert "result" not in body
    assert [h.status for h in world.svc.registry.handles()] == ["cancelled"]


@pytest.mark.asyncio
async def test_a_key_whose_run_was_cancelled_by_a_pause_starts_no_second_run(
    store, clock, world, monkeypatch
) -> None:
    """The owner pauses the grant while its run starts, and resumes it: the same key
    answers the run it started."""
    credential = _app_credential(store, clock)
    headers = {"Idempotency-Key": "nightly-1"}
    real = world.svc.start_definition

    async def pauses_the_grant_meanwhile(ref, **kwargs):
        out = await real(ref, **kwargs)
        world.ended.add(credential.grant_id)
        return out

    monkeypatch.setattr(world.svc, "start_definition", pauses_the_grant_meanwhile)
    first = await _start(world, {"workflow": "nightly"}, credential, headers)
    monkeypatch.setattr(world.svc, "start_definition", real)
    world.ended.discard(credential.grant_id)
    again = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert (first[0], first[1]["status"]) == (202, "cancelled")
    assert again == first
    assert len(world.svc.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["paused", "unreadable"])
async def test_a_run_that_finished_before_its_start_was_refused_is_answered_finished_and_kept(
    store, clock, world, monkeypatch, lost
) -> None:
    """The run is over when the check after its start refuses the app: the app is told what
    happened to it, without its result, and the same key finds that run."""
    credential = _app_credential(store, clock)
    headers = {"Idempotency-Key": "nightly-1"}
    real = world.svc.start_definition
    world.svc.release.set()

    with monkeypatch.context() as refusing:

        async def finishes_first(ref, **kwargs):
            out = await real(ref, **kwargs)
            handle = world.svc.registry.get(out["run_id"])
            await handle.task
            handle.result = {"answer": "not for this app now"}
            if lost == "paused":
                world.ended.add(credential.grant_id)
            else:
                refusing.setattr(cw, "_grant_works", _unreadable)
            return out

        refusing.setattr(world.svc, "start_definition", finishes_first)
        first = await _start(world, {"workflow": "nightly"}, credential, headers)
    world.ended.discard(credential.grant_id)
    again = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert (first[0], first[1]["status"], first[1]["error"]) == (202, "finished", None)
    assert "result" not in first[1]
    assert again == first
    assert [handle.status for handle in world.svc.registry.handles()] == ["finished"]
    assert len(world.svc.calls) == 1


def _unreadable(_grant_id: str) -> bool:
    raise OSError("disk")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lost, by_app",
    [
        ("grant unreadable", True),
        ("start not recorded", True),
        ("start not recorded", False),
        ("grant revoked", True),
        ("scope gone", True),
    ],
)
async def test_a_key_whose_run_was_cancelled_as_it_started_starts_no_second_run(
    store, clock, world, monkeypatch, lost, by_app
) -> None:
    """Whatever goes wrong once the run is registered, the key keeps the cancelled run."""
    from kiro_crew.dashboard.handlers import workflows as handlers

    credential = _app_credential(store, clock) if by_app else None
    headers = {"Idempotency-Key": "nightly-1"}
    real = world.svc.start_definition

    async def not_recorded(request, svc, body, start, **kwargs):
        await start()
        raise OSError("disk")

    with monkeypatch.context() as broken:

        async def loses_it_meanwhile(ref, **kwargs):
            out = await real(ref, **kwargs)
            if lost == "grant unreadable":
                broken.setattr(cw, "_grant_works", _unreadable)
            elif lost == "grant revoked":
                broken.setattr(cw, "_grant_works", _GRANT_WORKS)
                assert store.revoke_grant(credential.grant_id, caller=OWNER) is True
            elif lost == "scope gone":
                denied = contract_error(403, "insufficient_scope", "not given", "req_1")
                broken.setattr(crew_api_auth, "credential_refusal", AsyncMock(return_value=denied))
            return out

        broken.setattr(world.svc, "start_definition", loses_it_meanwhile)
        if lost == "start not recorded":
            broken.setattr(handlers, "_start_admitted", not_recorded)
        first = await _start(world, {"workflow": "nightly"}, credential, headers)
    again = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert first[0] == 202, first
    assert (first[1]["status"], first[1]["error"]) == ("cancelled", None)
    assert again == first
    assert len(world.svc.calls) == 1
    assert [h.status for h in world.svc.registry.handles()] == ["cancelled"]


class _CutOff:
    """Ends the first answer once its run is registered, then lets every later one through."""

    def __init__(self, monkeypatch, how: str) -> None:
        self.reached = asyncio.Event()
        self._how, self._real = how, cw._answer
        monkeypatch.setattr(cw, "_answer", self)

    async def __call__(self, *args: Any, **kwargs: Any) -> web.Response:
        if self.reached.is_set():
            return await self._real(*args, **kwargs)
        self.reached.set()
        if self._how == "answer fails":
            raise RuntimeError("no answer")
        await asyncio.Event().wait()
        raise AssertionError("not reached")


async def _start_cut_off(world, monkeypatch, how: str, credential: Any, headers: dict) -> None:
    cut = _CutOff(monkeypatch, how)
    first = asyncio.ensure_future(_start(world, {"workflow": "nightly"}, credential, headers))
    await await_until(cut.reached, what="the answer of the first start")
    if how == "request cancelled":
        first.cancel()
    with pytest.raises((RuntimeError, asyncio.CancelledError)):
        await first


@pytest.mark.asyncio
@pytest.mark.parametrize("by_app", [True, False])
@pytest.mark.parametrize("how", ["request cancelled", "answer fails"])
async def test_a_key_whose_start_got_no_answer_names_its_run_on_a_retry(
    store, clock, world, monkeypatch, how, by_app
) -> None:
    """The run is registered and the caller got no answer: the same key names that run."""
    credential = _app_credential(store, clock) if by_app else None
    headers = {"Idempotency-Key": "nightly-1"}
    await _start_cut_off(world, monkeypatch, how, credential, headers)
    status, body = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert len(world.svc.calls) == 1, "the key started a second run"
    (handle,) = world.svc.registry.handles()
    assert (status, body["id"], body["status"]) == (202, cw.public_id(handle.run_id), "running")
    _run(body)
    # Another request under the key is still refused.
    status, body = await _start(world, {"workflow": "nightly", "input": "x"}, credential, headers)
    assert (status, body["error"]["code"]) == (422, "idempotency_key_reused")


@pytest.mark.asyncio
@pytest.mark.parametrize("run_kept", [True, False])
async def test_a_key_with_no_answer_starts_no_second_run_after_a_restart(
    world, monkeypatch, run_kept
) -> None:
    """A new gateway reads the key from disk: it names the run while the run is kept, as
    the owner's is, and otherwise says the result is gone, as for an app's."""
    headers = {"Idempotency-Key": "nightly-1"}
    await _start_cut_off(world, monkeypatch, "request cancelled", None, headers)
    (handle,) = world.svc.registry.handles()
    world.idem = idempotency.IdempotencyStore(directory=world.idem.directory)
    if not run_kept:
        world.svc.registry = RunRegistry()
    # Until the workflow service is up nobody can say whether the run is kept.
    world.state.workflow_service = None
    status, body = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    world.state.workflow_service = world.svc
    status, body = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert len(world.svc.calls) == 1, "the key started a second run"
    if run_kept:
        assert (status, body["id"]) == (202, cw.public_id(handle.run_id))
    else:
        assert (status, body["error"]["code"]) == (404, "idempotency_result_gone")
    handle.task.cancel()


@pytest.mark.asyncio
async def test_a_key_that_cannot_be_saved_starts_no_run_and_stays_free(world, monkeypatch) -> None:
    headers = {"Idempotency-Key": "nightly-1"}
    with monkeypatch.context() as broken:
        broken.setattr(world.idem, "save", Mock(side_effect=OSError("disk")))
        status, body = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert world.svc.registry.handles() == []
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert body["error"]["message"] == "the workflow run did not start"
    status, body = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert (status, body["status"]) == (202, "running")
    assert len(world.svc.registry.handles()) == 1


@pytest.mark.asyncio
async def test_a_started_run_the_registry_no_longer_holds_is_not_started_again(
    world, monkeypatch
) -> None:
    headers = {"Idempotency-Key": "nightly-1"}
    real = world.svc.start_definition

    async def evicted_meanwhile(ref, **kwargs):
        out = await real(ref, **kwargs)
        await world.svc.registry.delete_async(out["run_id"])
        return out

    monkeypatch.setattr(world.svc, "start_definition", evicted_meanwhile)
    status, body = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    status, body = await _start(world, {"workflow": "nightly"}, headers=headers)
    assert (status, body["error"]["code"]) == (404, "idempotency_result_gone")
    assert len(world.svc.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("source_format", ["python", "task-plan"])
@pytest.mark.parametrize("refuses", [False, True])
async def test_the_service_names_the_run_before_it_runs(
    tmp_path, monkeypatch, task_runner_on, source_format, refuses
) -> None:
    """``before_start`` is awaited with the run's id while nothing of the run has run;
    when it raises, the run never does and none is left."""
    sessions = _make_mock_sessions()
    svc = WorkflowService(sessions=sessions, persist=False)
    ran: list[str] = []
    source = _SOURCE
    if source_format == "python":

        async def run(self, _source, *, run_id, **_kwargs):
            ran.append(run_id)
            return SimpleNamespace(
                ok=True, result=1, error=None, terminal_error=None, agent_results={}, source=""
            )

        monkeypatch.setattr("kiro_crew.workflows.runner.WorkflowRunner.run", run)
    else:
        source = "agents:\n  test:\n    prompt: run tests\n"
        runner = TaskRunner(
            sessions=sessions, auto_test=False, work_dir=tmp_path, workflow_service=svc
        )
        svc.attach_task_runner(runner)

        async def execute(project, _history_key):
            ran.append(project.workflow_run_id)

        monkeypatch.setattr(runner, "_execute_tasks", execute)
    saved = svc.save_definition(source, slug="nightly", name="Nightly", source_format=source_format)
    assert saved["ok"], saved
    named: list[str] = []

    async def before_start(run_id: str) -> None:
        await asyncio.sleep(0)
        assert ran == []
        named.append(run_id)
        if refuses:
            raise OSError("disk")

    if refuses:
        with pytest.raises(OSError):
            await svc.start_definition("nightly", before_start=before_start)
        await asyncio.sleep(0)
        assert (len(named), ran, svc.registry.handles()) == (1, [], [])
        return
    out = await svc.start_definition("nightly", before_start=before_start)
    task = svc.registry.get(out["run_id"]).task
    if task is not None:
        await await_until(task, what="the workflow run")
    if source_format == "task-plan":
        await await_until(runner._tasks[out["task_id"]], what="the task-plan run")
    assert named == ran == [out["run_id"]]


@pytest.fixture
def plan_world(world, tmp_path, task_runner_on):
    """*world* on the real services, with one saved task plan, ``nightly``. ``ran`` holds the
    runs whose steps began; ``restored()`` is the plans a gateway started now would load."""
    work_dir = tmp_path / "plans"
    work_dir.mkdir()
    sessions = _make_mock_sessions()
    world.svc.release.set()
    svc = WorkflowService(sessions=sessions, persist=False)
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=work_dir, workflow_service=svc)
    svc.attach_task_runner(runner)
    world.ran = []

    async def execute(project, _history_key):
        world.ran.append(project.workflow_run_id)

    runner._execute_tasks = execute
    source = "agents:\n  test:\n    prompt: run tests\n"
    saved = svc.save_definition(source, slug="nightly", name="N", source_format="task-plan")
    assert saved["ok"], saved
    world.state.workflow_service, world.state.task_runner = svc, runner
    world.runner, world.work_dir = runner, work_dir
    world.release, svc.release = world.svc.release, world.svc.release
    world.svc = svc

    def restored() -> list[str]:
        # On Windows a read that meets a run's snapshot replace fails, and the load starts empty.
        assert all(task.done() for task in runner._tasks.values()), "a run still writes runs.json"
        return list(TaskRunner(sessions=sessions, auto_test=False, work_dir=work_dir)._runs)

    world.restored = restored
    return world


_KEYED = {"Idempotency-Key": "nightly-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", ["before the key", "after the key"])
async def test_a_task_plan_stopped_around_its_key_leaves_no_plan(
    plan_world, monkeypatch, stopped
) -> None:
    """Nothing of the plan is kept until its key is: a retry finds no second plan."""
    real, on_disk = idempotency.keep_first, []

    async def stop(request, result_id=None):
        if stopped == "after the key":
            await real(request, result_id)
        on_disk.extend(plan_world.restored() + plan_world.svc.registry.handles())
        raise asyncio.CancelledError

    with monkeypatch.context() as stopping:
        stopping.setattr(idempotency, "keep_first", stop)
        with pytest.raises(asyncio.CancelledError):
            await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    assert on_disk == []
    assert plan_world.svc.registry.handles() == [] and not list(plan_world.work_dir.glob("plan_*"))
    plan_world.idem = idempotency.IdempotencyStore(directory=plan_world.idem.directory)
    status, body = await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    await await_until(asyncio.gather(*plan_world.runner._tasks.values()), what="the started run")
    if stopped == "before the key":
        assert (status, len(plan_world.restored())) == (202, 1)
    else:
        assert (status, body["error"]["code"]) == (404, "idempotency_result_gone")
        assert plan_world.restored() == []
    assert len(plan_world.ran) == len(plan_world.restored())


@pytest.mark.asyncio
@pytest.mark.parametrize("full_from", ["the key", "the plan", "the start"])
async def test_a_task_plan_on_a_full_disk_is_never_there_twice(
    plan_world, monkeypatch, full_from
) -> None:
    runner, writes = plan_world.runner, []
    commit = runner._commit_snapshot

    def full(seq, payload):
        writes.append(seq)
        if full_from != "the start" or len(writes) > 1:
            raise TaskSnapshotError("disk full")
        commit(seq, payload)

    with monkeypatch.context() as disk:
        disk.setattr(runner, "_commit_snapshot", full)
        if full_from == "the key":
            disk.setattr(plan_world.idem, "save", Mock(side_effect=OSError("disk full")))
        status, body = await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert plan_world.ran == []
    kept = [handle.run_id for handle in plan_world.svc.registry.handles()]
    status, body = await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    await await_until(asyncio.gather(*runner._tasks.values()), what="the started run")
    assert (status, len(runner._runs), len(plan_world.restored())) == (202, 1, 1)
    if full_from == "the start":
        # The disk took the plan and not its removal: the key names the plan that is there.
        assert [body["id"]] == [cw.public_id(run_id) for run_id in kept]
        assert plan_world.ran == []
    else:
        assert kept == []
        assert [body["id"]] == [cw.public_id(run_id) for run_id in plan_world.ran]


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_kept", [True, False])
async def test_a_task_plan_stopped_before_its_start_is_named_while_it_is_there(
    plan_world, monkeypatch, plan_kept
) -> None:
    """The gateway stops once the plan is on disk, or between its history record and it."""
    with monkeypatch.context() as stopping:
        stop = AsyncMock(side_effect=asyncio.CancelledError)
        stopping.setattr(plan_world.runner, "execute_plan", stop)
        with pytest.raises(asyncio.CancelledError):
            await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    (handle,) = plan_world.svc.registry.handles()
    assert (handle.status, list(plan_world.runner._runs)) == ("paused", [handle.task_id])
    if not plan_kept:
        plan_world.runner._runs.clear()
    status, body = await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    if plan_kept:
        assert (status, body["id"]) == (202, cw.public_id(handle.run_id))
    else:
        assert (status, body["error"]["code"]) == (404, "idempotency_result_gone")
    assert (plan_world.ran, len(plan_world.svc.registry.handles())) == ([], 1)


@pytest.mark.asyncio
async def test_a_task_plan_that_gets_no_run_id_does_not_start(plan_world, monkeypatch) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(plan_world.svc, "_new_run_id", AsyncMock(side_effect=OSError("no id")))
        status, body = await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert (plan_world.runner._runs, plan_world.runner._tasks, plan_world.ran) == ({}, {}, [])
    status, _body = await _start(plan_world, {"workflow": "nightly"}, headers=_KEYED)
    await await_until(asyncio.gather(*plan_world.runner._tasks.values()), what="the started run")
    assert (status, len(plan_world.ran)) == (202, 1)


@pytest.mark.asyncio
async def test_a_retry_whose_app_lost_its_access_meanwhile_reads_no_run(
    store, clock, world, monkeypatch
) -> None:
    credential = _app_credential(store, clock)
    await _start_cut_off(world, monkeypatch, "answer fails", credential, _KEYED)
    real = cw.served

    def ends_as_it_is_read(handle, **kwargs):
        world.ended.add(credential.grant_id)
        return real(handle, **kwargs)

    monkeypatch.setattr(cw, "served", ends_as_it_is_read)
    status, body = await _start(world, {"workflow": "nightly"}, credential, _KEYED)
    assert (status, body["error"]["code"]) == (401, "token_revoked")
    assert "id" not in body and len(world.svc.calls) == 1


@pytest.mark.asyncio
async def test_a_grant_unreadable_before_the_start_leaves_the_key_free(
    store, clock, world, monkeypatch
) -> None:
    credential = _app_credential(store, clock)
    headers = {"Idempotency-Key": "nightly-1"}
    with monkeypatch.context() as broken:
        broken.setattr(cw, "_grant_works", _unreadable)
        status, body = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert world.svc.calls == []
    status, body = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert (status, body["status"], len(world.svc.calls)) == (202, "running", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("taken", ["before the start", "while it starts"])
async def test_a_start_whose_scope_was_taken_away_meanwhile_leaves_no_run_running(
    store, clock, world, monkeypatch, taken
) -> None:
    """The grant works on; only the right to start a workflow is gone."""
    credential = _app_credential(store, clock)
    denied = contract_error(403, "insufficient_scope", "not given", "req_1")

    def take_it_away() -> None:
        monkeypatch.setattr(crew_api_auth, "credential_refusal", AsyncMock(return_value=denied))

    works = cw._grant_works
    real = world.svc.start_definition

    def works_as_it_goes(grant_id: str) -> bool:
        if taken == "before the start":
            take_it_away()
        return works(grant_id)

    async def starts_as_it_goes(ref, **kwargs):
        out = await real(ref, **kwargs)
        take_it_away()
        return out

    monkeypatch.setattr(cw, "_grant_works", works_as_it_goes)
    monkeypatch.setattr(world.svc, "start_definition", starts_as_it_goes)
    status, body = await _start(world, {"workflow": "nightly"}, credential)
    left = [h.status for h in world.svc.registry.handles()]
    if taken == "before the start":
        assert (status, body["error"]["code"], left) == (403, "insufficient_scope", [])
    else:
        assert (status, body["status"], left) == (202, "cancelled", ["cancelled"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how, status, code, row",
    [
        ("revoked", 401, "token_revoked", "token-revoked"),
        ("paused", 403, "grant_paused", "grant_paused"),
    ],
)
async def test_a_start_whose_grant_ended_meanwhile_leaves_one_denied_row(
    store, clock, world, monkeypatch, how, status, code, row
) -> None:
    """The grant stops working after the key's last check and before the run would start."""
    token = _grant(store, clock, [ENTITLEMENT])["access_token"]
    monkeypatch.setattr(crew_api_auth, "sel", lambda: world.audit)
    monkeypatch.setattr(crew_api_auth, "is_direct_local_request", lambda _request: True)
    stopped = []

    async def judge_once_stopped(*args: Any, **kwargs: Any) -> Any:
        return await _JUDGE(*args, **kwargs) if stopped else None

    def stops_as_it_is_asked(grant_id: str) -> bool:
        if how == "revoked":
            stopped.append(store.revoke_grant(grant_id, caller=OWNER))
        else:
            stopped.append(store.update(grant_id, pause=True, bots=None, caller=OWNER))
        return False

    monkeypatch.setattr(crew_api_auth, "credential_refusal", judge_once_stopped)
    monkeypatch.setattr(cw, "_grant_works", stops_as_it_is_asked)
    answer = await _start(world, {"workflow": "nightly"}, store.verify(token), kit._bearer(token))
    assert (answer[0], answer[1]["error"]["code"]) == (status, code)
    assert world.svc.calls == []
    rows = [call.kwargs for call in world.audit.log_api_access.call_args_list]
    assert [found["error"] for found in rows if found["outcome"] == "denied"] == [row]


@pytest.mark.asyncio
async def test_a_tick_on_a_revision_the_owner_did_not_see_is_refused(tmp_path, monkeypatch) -> None:
    status, body, library, created = await _put_apps(
        tmp_path,
        monkeypatch,
        app_name="",
        body={"allowed": True, "expected_revision": 1},
        ref="",
        revised=True,
    )
    assert status == 409, body
    assert body["code"] == "workflow_definition_conflict"
    assert not apps_may_run(library.get(created["id"]))


@pytest.mark.asyncio
async def test_a_tick_on_the_revision_the_owner_saw_allows_it(tmp_path, monkeypatch) -> None:
    status, body, library, created = await _put_apps(
        tmp_path,
        monkeypatch,
        app_name="",
        body={"allowed": True, "expected_revision": 2},
        ref="",
        revised=True,
    )
    assert status == 200, body
    assert body["definition"][APPS_ALLOWED_KEY] == 2
    assert apps_may_run(library.get(created["id"]))


def test_the_library_refuses_a_tick_on_a_stale_revision(tmp_path: Path) -> None:
    from kiro_crew.workflows.library import WorkflowRevisionMovedError

    library = WorkflowDefinitionLibrary(tmp_path)
    created = library.create(source=_SOURCE, name="Nightly")
    library.update(created["id"], source=_SOURCE + "\n", expected_revision=1)
    with pytest.raises(WorkflowRevisionMovedError):
        library.set_apps_allowed(created["id"], True, expected_revision=1)
    assert not apps_may_run(library.get(created["id"]))
    # Without it, the current revision is allowed, as before.
    assert library.set_apps_allowed(created["id"], True)[APPS_ALLOWED_KEY] == 2


@pytest.mark.asyncio
async def test_a_teammate_who_passes_the_owner_gate_cannot_allow_apps(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import _shared

    async def teammate_passes(request, operation):
        return None

    # A Shared Crew teammate passes the dashboard's owner gate on this route.
    monkeypatch.setattr(_shared, "require_owner_dashboard_request", teammate_passes)
    status, body, library, created = await _put_apps(
        tmp_path,
        monkeypatch,
        app_name="",
        body={"allowed": True},
        ref="",
        user="relay:teammate",
    )
    assert (status, body["code"]) == (403, "owner_only")
    assert not apps_may_run(library.get(created["id"]))


#: What a start answers when access goes after its first check and before the run starts.
_LOST_BEFORE_START = {
    "revoked": (401, "token_revoked"),
    "paused": (403, "grant_paused"),
    "scope removed": (403, "insufficient_scope"),
    "grant unreadable": (503, "instance_unavailable"),
}


def _lose_access(patch: Any, world: Any, grant_id: str, lost: str) -> None:
    if lost == "revoked":
        world.ended.add(grant_id)
    elif lost == "grant unreadable":
        patch.setattr(cw, "_grant_works", _unreadable)
    else:
        code = _LOST_BEFORE_START[lost][1]
        denied = contract_error(403, code, "taken away", "req_1")
        patch.setattr(crew_api_auth, "credential_refusal", AsyncMock(return_value=denied))


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["context capture", "admission", "key write"])
@pytest.mark.parametrize("lost", sorted(_LOST_BEFORE_START))
async def test_access_lost_after_the_first_check_starts_no_run_and_frees_the_slot(
    store, clock, world, monkeypatch, during, lost
) -> None:
    """The context capture, the admission and the key's write come after the first check:
    a start judged again right before the run starts nothing, gives its slot back,
    answers the refusal and keeps nothing for the key."""
    from kiro_crew import workflow_memory
    from kiro_crew.dashboard.handlers import workflows as handlers

    credential = _app_credential(store, clock)
    headers = {"Idempotency-Key": "nightly-1"}
    abandoned: list[bool] = []
    capture = workflow_memory.capture_execution
    admit = handlers._admit_workflow_run
    keep = cw.idempotency.keep_first

    with monkeypatch.context() as patch:

        def captures_as_access_goes() -> Any:
            if during == "context capture":
                _lose_access(patch, world, credential.grant_id, lost)
            return capture()

        async def admits_as_access_goes(*args: Any, **kwargs: Any) -> Any:
            admission = await admit(*args, **kwargs)
            give_back = admission.abandon

            async def abandon() -> None:
                abandoned.append(True)
                await give_back()

            patch.setattr(admission, "abandon", abandon)
            if during == "admission":
                _lose_access(patch, world, credential.grant_id, lost)
            return admission

        async def keeps_as_access_goes(request: Any, run_id: str) -> None:
            await keep(request, run_id)
            if during == "key write":
                _lose_access(patch, world, credential.grant_id, lost)

        patch.setattr(cw.idempotency, "keep_first", keeps_as_access_goes)
        patch.setattr(workflow_memory, "capture_execution", captures_as_access_goes)
        patch.setattr(handlers, "_admit_workflow_run", admits_as_access_goes)
        status, body = await _start(world, {"workflow": "nightly"}, credential, headers)
        assert (status, body["error"]["code"]) == _LOST_BEFORE_START[lost]
        assert world.svc.registry.handles() == []
        assert abandoned == [True]
    world.ended.discard(credential.grant_id)
    # Access is back: the same key starts one run.
    status, body = await _start(world, {"workflow": "nightly"}, credential, headers)
    assert (status, body["status"], len(world.svc.registry.handles())) == (202, "running", 1)


@pytest.mark.asyncio
async def test_a_start_refused_before_the_run_whose_slot_release_fails_is_that_refusal(
    store, clock, world, monkeypatch
) -> None:
    """Giving the slot back can fail after the last check refused the start: the answer
    is still that refusal, not a retryable 503, and no run starts."""
    from kiro_crew.dashboard.handlers import workflows as handlers

    credential = _app_credential(store, clock)
    admit = handlers._admit_workflow_run

    async def admits_as_access_goes(*args: Any, **kwargs: Any) -> Any:
        admission = await admit(*args, **kwargs)

        async def abandon() -> None:
            raise RuntimeError("slot store unavailable")

        monkeypatch.setattr(admission, "abandon", abandon)
        _lose_access(monkeypatch, world, credential.grant_id, "paused")
        return admission

    monkeypatch.setattr(handlers, "_admit_workflow_run", admits_as_access_goes)
    status, body = await _start(world, {"workflow": "nightly"}, credential)
    assert (status, body["error"]["code"]) == (403, "grant_paused")
    assert world.svc.registry.handles() == []


@pytest.mark.asyncio
async def test_a_run_that_finished_as_access_went_is_answered_finished_and_kept(
    store, clock, world, monkeypatch
) -> None:
    """Access goes while the run starts, and the run ends before the check after the
    start: nothing is left to cancel, the start answers the finished run without its
    result, and the same key answers it again."""
    credential = _app_credential(store, clock)
    headers = {"Idempotency-Key": "nightly-1"}
    real = world.svc.start_definition

    async def finishes_as_access_goes(ref, **kwargs):
        out = await real(ref, **kwargs)
        world.svc.release.set()
        await world.svc.registry.get(out["run_id"]).task
        world.ended.add(credential.grant_id)
        return out

    monkeypatch.setattr(world.svc, "start_definition", finishes_as_access_goes)
    first = await _start(world, {"workflow": "nightly"}, credential, headers)
    world.ended.discard(credential.grant_id)
    again = await _start(world, {"workflow": "nightly"}, credential, headers)
    _run(first[1])
    assert (first[0], first[1]["status"], first[1]["error"]) == (202, "finished", None)
    assert "result" not in first[1]
    assert again == first
    assert len(world.svc.calls) == 1


async def _cancel_as_access_goes(
    store, world, monkeypatch, token: str, lost: str, *, finished: bool
) -> tuple[int, Any]:
    """Cancel the app's one run, taking its access away (*lost*) as the cancel settles."""
    credential = store.verify(token)
    _s, run = await _start(world, {"workflow": "nightly"}, credential)
    if finished:
        world.svc.release.set()
        await world.svc.registry.handles()[0].task
    settle = cw._cancel_and_settle

    async def settles_as_access_goes(svc: Any, *handles: Any) -> None:
        await settle(svc, *handles)
        if lost == "revoked":
            assert store.revoke_grant(credential.grant_id, caller=OWNER) is True
        elif lost == "paused":
            assert store.update(credential.grant_id, pause=True, bots=None, caller=OWNER)
        elif lost == "scope removed":
            assert store.update(
                credential.grant_id, pause=False, bots=None, caller=OWNER, entitlements=[]
            )
        elif lost == "grant unreadable":
            monkeypatch.setattr(la, "gateway_local_authorization", Mock(side_effect=OSError))

    monkeypatch.setattr(cw, "_cancel_and_settle", settles_as_access_goes)
    monkeypatch.setattr(crew_api_auth, "credential_refusal", _JUDGE)
    monkeypatch.setattr(crew_api_auth, "sel", lambda: world.audit)
    request = _request(
        world, "POST", cw.CANCEL_PATH, match={"run_id": run["id"]}, headers=kit._bearer(token)
    )
    return await _call(cw.api_workflow_run_cancel, _as_app(request, credential))


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [False, True])
@pytest.mark.parametrize("lost", ["revoked", "paused", "scope removed", "grant unreadable"])
async def test_a_cancel_whose_access_went_meanwhile_answers_the_run_without_its_text(
    store, clock, world, monkeypatch, lost, finished
) -> None:
    """The cancel is made, so it answers 200; the run's result and error text are left
    out once the app may not read the run."""
    token = _grant(store, clock, [ENTITLEMENT])["access_token"]
    status, body = await _cancel_as_access_goes(
        store, world, monkeypatch, token, lost, finished=finished
    )
    ended = "finished" if finished else "cancelled"
    _run(body)
    assert (status, body["status"], body["error"]) == (200, ended, None)
    assert "result" not in body
    assert [h.status for h in world.svc.registry.handles()] == [ended]


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [False, True])
async def test_a_cancel_whose_access_holds_answers_the_whole_run(
    store, clock, world, monkeypatch, finished
) -> None:
    token = _grant(store, clock, [ENTITLEMENT])["access_token"]
    status, body = await _cancel_as_access_goes(
        store, world, monkeypatch, token, "nothing", finished=finished
    )
    _run(body)
    if finished:
        assert (status, body["status"], body["result"]) == (200, "finished", {"answer": 42})
    else:
        assert (status, body["status"], body["error"]) == (200, "cancelled", "cancelled")
