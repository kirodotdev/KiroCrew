"""An app's scheduled model turn names one of the app's own agents.

A job that names no agent runs on the owner's default agent, with every tool the
owner has. So an app may not create one, or clear the agent of one it has, on any
entry it reaches: ``POST /api/crons`` and ``PATCH /api/crons/{id}`` from an app
token, the ``cron_add`` and ``cron_update`` tools from an app's session, and the App
Kit SDK (which the manifest bridge creates through). A job stored before that rule
is refused when it fires. The owner's own jobs are unchanged, a ``command`` or
``script`` job or a ``notify_only`` reminder runs no agent and is not judged, and an app
whose manifest names its own agents has its existing agentless jobs moved onto them by
an upgrade (planted below in the shape Ops Mission Control's manifest has).

A job released from an app's job (its maker removed, or the maker run's history
deleted) records that app in ``released_app_origin``, so the rule still holds for
it and for the jobs it makes. No caller sets the field, the owner's adopt clears
it, and the app's own lifecycle leaves such a job in place.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import planted_agent_cron_app as planted
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from slack_gateway_cron_exec_coverage_helpers import (
    _cron_message_cb,
    _job,
    _make_orchestrator,
    _message_arm_sessions,
    _mock_dashboard_state,
)

from kiro_crew import mcp_cron, member_memory_auth
from kiro_crew.agent_spec_format import NATIVE_SKILL_ALIAS_PREFIX
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.cron import CronService
from kiro_crew.cron_service.identity import (
    APP_JOB_NEEDS_AGENT,
    app_schedule_lacks_agent,
    app_update_lacks_agent,
)
from kiro_crew.dashboard import remote_woken, session_control, token_auth
from kiro_crew.dashboard.handlers import cron as cron_handlers
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution
from kiro_crew.slack import gateway as gw
from kiro_crew.slack.gateway_runtime.cron_fire import _app_job_lacks_agent, _CronCapture

APP = "shop"
OWN_AGENT = "shop-helper"
#: An app's session that runs on the app's own agent, and one on the owner's floor.
APP_SESSION = "dashboard:shop-1"
FLOOR_SESSION = "dashboard:shop-2"
OPS = planted.NAME


@pytest.fixture(autouse=True)
def _no_woken_bot(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """As on a gateway that started: the record of woken Bots was read, and no Bot is in it."""
    _floor_monkeypatch.setattr(remote_woken, "_woken", {})


def _template(name: str) -> ExecutionContext:
    return ExecutionContext(None, MemoryStoreRef("default"), "template", name)


@pytest.fixture
def svc(tmp_path) -> CronService:
    return CronService(base_dir=tmp_path / "crons")


@pytest.fixture
def sel_calls(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    import kiro_crew.apps.cron_sdk as cron_sdk_mod
    import kiro_crew.sel as sel_mod

    recorder = MagicMock()
    monkeypatch.setattr(sel_mod, "sel", lambda: recorder)
    # The SDK binds sel at import.
    monkeypatch.setattr(cron_sdk_mod, "sel", lambda: recorder)
    return recorder


def _denials(sel_calls: MagicMock) -> list[tuple[str, str]]:
    return [
        (call.kwargs["caller"], call.kwargs["operation"])
        for call in sel_calls.log_api_access.call_args_list
        if call.kwargs.get("outcome") == "denied"
    ]


# ── The rule ──

SKILL_VIEW = f"{NATIVE_SKILL_ALIAS_PREFIX}0a1b2c3d"


@pytest.mark.parametrize(
    ("fields", "lacks"),
    [
        ({}, True),
        ({"agent_id": "kirocrew"}, True),
        ({"agent_id": "  "}, True),
        ({"agent_id": OWN_AGENT}, False),
        ({"member_id": "m-1"}, False),
        ({"command": "echo hi"}, False),
        ({"script": "job.py:run"}, False),
        ({"notify_only": True}, False),
        ({"notify_only": False}, True),
        ({"agent_sequence": ["a", "b"]}, False),
        # Each dispatching step is judged: one that names no agent runs the floor.
        ({"agent_sequence": ["kirocrew", "b"]}, True),
        ({"agent_id": OWN_AGENT, "agent_sequence": ["a", ""]}, True),
        # One entry is dormant: dispatch falls through to agent_id.
        ({"agent_sequence": ["a"]}, True),
        # A skill view runs the agent it was projected from, which may be the floor.
        ({"agent_id": SKILL_VIEW}, True),
        ({"agent_sequence": [SKILL_VIEW, OWN_AGENT]}, True),
    ],
)
def test_which_schedules_name_no_agent(fields, lacks) -> None:
    agent, member = fields.pop("agent_id", ""), fields.pop("member_id", "")
    assert app_schedule_lacks_agent(agent, member, **fields) is lacks


def test_a_tool_create_runs_on_the_agent_its_session_runs_on() -> None:
    bind_session_execution(APP_SESSION, _template(OWN_AGENT))
    bind_session_execution(FLOOR_SESSION, _template("kirocrew"))

    assert app_schedule_lacks_agent("", "", maker_session=APP_SESSION) is False
    assert app_schedule_lacks_agent("", "", maker_session=FLOOR_SESSION) is True
    # Naming the floor is naming no agent, whatever the session runs on.
    assert app_schedule_lacks_agent("kirocrew", "", maker_session=APP_SESSION) is True


def test_an_update_that_clears_the_agent_lacks_one() -> None:
    job = SimpleNamespace(
        agent_id=OWN_AGENT,
        member_id="",
        execution_context=None,
        agent_sequence=[],
        command="",
        script="",
        notify_only=False,
    )
    assert app_update_lacks_agent(job, "") is True
    assert app_update_lacks_agent(job, OWN_AGENT) is False
    assert app_update_lacks_agent(job, "other-agent") is False
    # An unchanged empty name moves nothing.
    assert app_update_lacks_agent(SimpleNamespace(**{**vars(job), "agent_id": ""}), "") is False


def test_an_update_can_clear_a_reminders_agent() -> None:
    job = _job(agent_id=OWN_AGENT, notify_only=True)
    assert app_update_lacks_agent(job, "") is False


# ── POST and PATCH /api/crons ──


@pytest.fixture
def grant_crons(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        token_auth, "_app_api_allowlist", lambda name: ("/api/crons", "/api/crons/*")
    )


async def _crons_request(
    svc: CronService, app_claim: str, method: str, path: str, body: dict
) -> tuple[int, dict]:
    @web.middleware
    async def identity(request: web.Request, handler):
        request["user"] = "local-app"
        request["app"] = app_claim
        if app_claim:
            denied = token_auth._enforce_app_scope(request, app_claim, request.path)
            if denied is not None:
                return denied
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = SimpleNamespace(
        crons=svc, owner_id="", push_refresh=MagicMock(), has_slot=MagicMock(return_value=False)
    )
    app.router.add_post("/api/crons", cron_handlers.api_crons_create)
    app.router.add_patch("/api/crons/{job_id}", cron_handlers.api_cron_update)
    async with TestClient(TestServer(app)) as client:
        # flake-ok: the in-process test server answers on its own; pytest-timeout bounds the test
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


_BODY = {"name": "job", "message": "task", "every": 3600}


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [None, "", "kirocrew"])
async def test_an_app_token_cannot_schedule_a_job_with_no_agent(
    svc, grant_crons, sel_calls, agent
) -> None:
    body = dict(_BODY) if agent is None else {**_BODY, "agent": agent}

    status, payload = await _crons_request(svc, APP, "POST", "/api/crons", body)

    assert (status, payload["code"]) == (400, "app_cron_agent_required"), payload
    assert payload["error"] == APP_JOB_NEEDS_AGENT
    assert svc.list_jobs() == []
    assert _denials(sel_calls) == [(f"app:{APP}", "crons.create")]


@pytest.mark.asyncio
async def test_an_app_token_cannot_clear_its_jobs_agent(svc, grant_crons, sel_calls) -> None:
    status, payload = await _crons_request(
        svc, APP, "POST", "/api/crons", {**_BODY, "agent": OWN_AGENT}
    )
    assert status == 200, payload
    job_id = payload["id"]

    status, payload = await _crons_request(svc, APP, "PATCH", f"/api/crons/{job_id}", {"agent": ""})

    assert (status, payload["code"]) == (400, "app_cron_agent_required"), payload
    (job,) = svc.list_jobs()
    assert (job.agent_id, job.execution_context["template_id"]) == (OWN_AGENT, OWN_AGENT)
    assert (f"app:{APP}", "crons.update") in _denials(sel_calls)


@pytest.mark.asyncio
async def test_the_owner_still_schedules_and_clears_with_no_agent(svc, sel_calls) -> None:
    status, payload = await _crons_request(svc, "", "POST", "/api/crons", dict(_BODY))
    assert status == 200, payload
    status, payload = await _crons_request(
        svc, "", "PATCH", f"/api/crons/{payload['id']}", {"agent": ""}
    )
    assert status == 200, payload

    (job,) = svc.list_jobs()
    assert (job.created_by, job.agent_id) == ("", "")
    assert _denials(sel_calls) == []


@pytest.mark.asyncio
async def test_no_rest_create_or_update_sets_the_released_app_origin(svc, sel_calls) -> None:
    status, payload = await _crons_request(
        svc, "", "POST", "/api/crons", {**_BODY, "released_app_origin": APP}
    )
    assert status == 200, payload
    path = f"/api/crons/{payload['id']}"
    # Alone, the key is no field this route updates.
    status, payload = await _crons_request(svc, "", "PATCH", path, {"released_app_origin": APP})
    assert (status, payload) == (400, {"error": "no fields to update"})
    status, payload = await _crons_request(
        svc, "", "PATCH", path, {"message": "new", "released_app_origin": APP}
    )
    assert status == 200, payload

    (job,) = CronService(base_dir=svc._dir).list_jobs()
    assert (job.message, job.released_app_origin) == ("new", "")


@pytest.mark.usefixtures("named_cron_caller")
def test_no_cron_tool_sets_the_released_app_origin(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)

    added = mcp_cron._call_tool_locally("cron_add", {**_BODY, "released_app_origin": APP})
    assert "released_app_origin" in added
    assert CronService(base_dir=tmp_path).list_jobs() == []
    assert "Added job" in mcp_cron._call_tool_locally("cron_add", dict(_BODY))
    (job,) = CronService(base_dir=tmp_path).list_jobs()
    updated = mcp_cron._call_tool_locally(
        "cron_update", {"job_id": job.id, "released_app_origin": APP}
    )
    assert "released_app_origin" in updated

    (job,) = CronService(base_dir=tmp_path).list_jobs()
    assert job.released_app_origin == ""


# ── POST /api/crons/tools ──


@pytest.fixture
def tool_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    async def _store(request: web.Request, state: object, operation: str):
        return "", None

    monkeypatch.setattr(cron_handlers, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(session_control, "is_person_tab", lambda state, session_key: False)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    calls: list[tuple[str, dict]] = []

    def _local(name: str, arguments: dict) -> str:
        calls.append((name, arguments))
        return "ok"

    monkeypatch.setattr(mcp_cron, "_call_tool_locally", _local)
    bind_session_execution(APP_SESSION, _template(OWN_AGENT))
    bind_session_execution(FLOOR_SESSION, _template("kirocrew"))
    return calls


async def _tool(
    app_claim: str, session: str, name: str, arguments: dict, crons=None
) -> tuple[int, dict]:
    @web.middleware
    async def internal(request: web.Request, handler):
        request["internal_auth"] = True
        if app_claim:
            request["app"] = app_claim
        return await handler(request)

    app = web.Application(middlewares=[internal])
    app["state"] = SimpleNamespace(push_refresh=MagicMock(), _slots={})
    if crons is not None:
        app["state"].crons = crons
    app.router.add_post("/api/crons/tools", cron_handlers.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        # flake-ok: the in-process test server answers on its own; pytest-timeout bounds the test
        resp = await client.post(
            "/api/crons/tools",
            json={"name": name, "arguments": arguments},
            headers={"X-Session-Key": session},
        )
        return resp.status, await resp.json()


_ADD = {"name": "job", "message": "task", "every": 3600}


@pytest.mark.asyncio
async def test_cron_add_from_an_app_session_on_the_floor_is_refused(tool_calls, sel_calls) -> None:
    status, payload = await _tool(APP, FLOOR_SESSION, "cron_add", dict(_ADD))

    assert (status, payload) == (200, {"result": f"Error: {APP_JOB_NEEDS_AGENT}"})
    assert tool_calls == []
    assert _denials(sel_calls) == [(f"app:{APP}", "cron.tools")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("app_claim", "session", "extra"),
    [
        # The app's session runs on the app's agent, so the job does too.
        (APP, APP_SESSION, {}),
        (APP, FLOOR_SESSION, {"agent": OWN_AGENT}),
        (APP, FLOOR_SESSION, {"command": "echo hi"}),
        (APP, FLOOR_SESSION, {"notify_only": True}),
        # The owner's own session names no agent, as before.
        ("", "dashboard:mine", {}),
    ],
)
async def test_cron_add_still_runs_for_every_other_caller(
    tool_calls, sel_calls, app_claim, session, extra
) -> None:
    arguments = {**_ADD, **extra}

    status, payload = await _tool(app_claim, session, "cron_add", arguments)

    assert (status, payload) == (200, {"result": "ok"})
    assert [name for name, _ in tool_calls] == ["cron_add"]
    assert _denials(sel_calls) == []


@pytest.mark.asyncio
async def test_a_run_of_a_job_an_app_session_made_is_held_to_the_rule(
    tool_calls, sel_calls
) -> None:
    """The run carries no app claim and its job no ``app:`` tag; its record names the app."""
    run = "cron:a1b2c3d4"
    await asyncio.to_thread(
        bind_session_execution,
        run,
        ExecutionContext(None, MemoryStoreRef("default"), "template", OWN_AGENT, app=APP),
    )

    status, payload = await _tool("", run, "cron_add", {**_ADD, "agent": "kirocrew"})
    assert payload == {"result": f"Error: {APP_JOB_NEEDS_AGENT}"}
    assert _denials(sel_calls) == [(f"app:{APP}", "cron.tools")]

    # With no agent the job runs on the run's own template, the app's agent.
    status, payload = await _tool("", run, "cron_add", dict(_ADD))
    assert payload == {"result": "ok"}
    assert [name for name, _ in tool_calls] == ["cron_add"]


@pytest.mark.asyncio
async def test_cron_update_from_an_app_session_cannot_clear_the_agent(
    svc, tool_calls, sel_calls
) -> None:
    job = await svc.add_job_async("job", "task", every_secs=3600, agent_id=OWN_AGENT)

    status, payload = await _tool(
        APP, APP_SESSION, "cron_update", {"job_id": job.id, "agent": ""}, crons=svc
    )
    assert payload == {"result": f"Error: {APP_JOB_NEEDS_AGENT}"}
    status, payload = await _tool(
        APP, APP_SESSION, "cron_update", {"job_id": job.id, "message": "new"}, crons=svc
    )
    assert payload == {"result": "ok"}
    assert [name for name, _ in tool_calls] == ["cron_update"]


@pytest.fixture
def app_update_request(monkeypatch):
    async def call(svc, arguments):
        app = web.Application()
        app["state"] = SimpleNamespace(crons=svc, push_refresh=MagicMock(), _slots={})
        request = make_mocked_request(
            "POST", "/api/crons/tools", headers={"X-Session-Key": APP_SESSION}, app=app
        )
        request["internal_auth"] = True
        request["app"] = APP
        monkeypatch.setattr(
            cron_handlers,
            "read_bounded_json",
            AsyncMock(return_value=({"name": "cron_update", "arguments": arguments}, None)),
        )
        response = await cron_handlers.api_cron_tools(request)
        return response.status, json.loads(response.text)

    return call


@pytest.mark.asyncio
async def test_cron_update_refreshes_a_job_written_by_another_service(
    svc, tool_calls, sel_calls, app_update_request
) -> None:
    writer = CronService(base_dir=svc._dir)
    job = await writer.add_job_async(
        "job", "task", every_secs=3600, agent_id=OWN_AGENT, session_key=APP_SESSION
    )
    assert svc.get_job(job.id) is None

    status, payload = await app_update_request(svc, {"job_id": job.id, "agent": ""})

    assert (status, payload) == (200, {"result": f"Error: {APP_JOB_NEEDS_AGENT}"})
    assert tool_calls == []
    assert svc.get_job(job.id) is not None
    stored = await writer.get_job_async(job.id)
    assert stored is not None and stored.agent_id == OWN_AGENT


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["", OWN_AGENT])
async def test_cron_update_with_an_unresolved_job_requires_an_agent(
    svc, tool_calls, sel_calls, app_update_request, agent
) -> None:
    arguments = {"job_id": "deadbeef", "agent": agent}

    status, payload = await app_update_request(svc, arguments)

    if agent:
        assert (status, payload) == (200, {"result": "ok"})
        assert tool_calls == [("cron_update", arguments)]
    else:
        assert (status, payload) == (200, {"result": f"Error: {APP_JOB_NEEDS_AGENT}"})
        assert tool_calls == []


@pytest.mark.asyncio
async def test_cron_update_from_an_app_session_can_clear_a_reminders_agent(
    svc, tool_calls, sel_calls
) -> None:
    job = await svc.add_job_async(
        "reminder", "remember", every_secs=3600, agent_id=OWN_AGENT, notify_only=True
    )

    status, payload = await _tool(
        APP, FLOOR_SESSION, "cron_update", {"job_id": job.id, "agent": ""}, crons=svc
    )

    assert (status, payload) == (200, {"result": "ok"})
    assert [name for name, _ in tool_calls] == ["cron_update"]
    assert _denials(sel_calls) == []


# ── The App Kit SDK ──


def test_the_sdk_refuses_a_model_job_with_no_agent(svc, sel_calls) -> None:
    sdk = CronSDK(APP, svc)

    with pytest.raises(ValueError, match="must name one of the app's own agents"):
        sdk.add_job(f"{APP}/poll", "go", every_secs=600)
    assert svc.list_jobs() == []
    assert ("cron_sdk", "cron_agent_vetted") in _denials(sel_calls)

    job = sdk.add_job(f"{APP}/poll", "go", every_secs=600, agent=OWN_AGENT)
    with pytest.raises(ValueError, match="must name one of the app's own agents"):
        sdk.update_job(job.id, agent_id="")
    assert sdk.update_job(job.id, message="changed").message == "changed"


def test_the_sdk_cannot_set_the_released_app_origin(svc, sel_calls) -> None:
    sdk = CronSDK(APP, svc)

    with pytest.raises(TypeError, match="released_app_origin"):
        sdk.add_job(f"{APP}/poll", "go", every_secs=600, agent=OWN_AGENT, released_app_origin=APP)
    job = sdk.add_job(f"{APP}/poll", "go", every_secs=600, agent=OWN_AGENT)
    sdk.update_job(job.id, released_app_origin=APP)

    (stored,) = CronService(base_dir=svc._dir).list_jobs()
    assert stored.released_app_origin == ""


@pytest.mark.asyncio
@pytest.mark.usefixtures("command_crons_run_here")
async def test_the_sdk_still_creates_a_command_job_with_no_agent(svc) -> None:
    job = await CronSDK(APP, svc).add_job_async(f"{APP}/ping", "", every_secs=600, command="true")
    assert (job.created_by, job.agent_id, job.command) == (f"app:{APP}", "", "true")


# ── At fire time ──


def _capture(agent: str = "kirocrew", *, substituted: bool = False) -> _CronCapture:
    return _CronCapture("cron:j1", "go", [], _template(agent), "default", agent, substituted)


def _orch(slots: dict | None = None, jobs: list | None = None) -> SimpleNamespace:
    state = SimpleNamespace(_slots=slots or {}, crons=SimpleNamespace(_jobs=jobs or []))
    return SimpleNamespace(dashboard_state=state)


@pytest.mark.parametrize(
    ("job", "cap", "lacks"),
    [
        ({"created_by": f"app:{APP}"}, _capture(), True),
        ({"created_by": f"app:{APP}"}, _capture("my-default", substituted=True), True),
        ({"created_by": f"app:{APP}", "agent_id": OWN_AGENT}, _capture(OWN_AGENT), False),
        ({"created_by": f"app:{APP}", "command": "true"}, _capture(), False),
        ({"created_by": f"app:{APP}", "script": "j.py:run"}, _capture(), False),
        ({"created_by": f"app:{APP}", "notify_only": True}, _capture(), False),
        (
            {"created_by": f"app:{APP}", "agent_sequence": ["kirocrew", OWN_AGENT]},
            _CronCapture(
                "cron:j1",
                "go",
                ["kirocrew", OWN_AGENT],
                _template(OWN_AGENT),
                "default",
                OWN_AGENT,
                False,
            ),
            True,
        ),
        (
            {"created_by": f"app:{APP}", "agent_sequence": [OWN_AGENT, "other-agent"]},
            _CronCapture(
                "cron:j1",
                "go",
                [OWN_AGENT, "other-agent"],
                _template(OWN_AGENT),
                "default",
                OWN_AGENT,
                False,
            ),
            False,
        ),
        # The owner's own job keeps running on the default agent.
        ({"created_by": ""}, _capture(), False),
        ({"created_by": "U_OWNER"}, _capture("my-default", substituted=True), False),
    ],
)
def test_which_fires_are_refused(job, cap, lacks) -> None:
    assert _app_job_lacks_agent(_orch(), _job(**job), cap) is lacks


def test_a_job_whose_capture_names_an_app_is_the_apps() -> None:
    job = _job(created_by="", session_key="cron:gone1234")
    cap = _CronCapture(
        "cron:j1",
        "go",
        [],
        ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew", app=APP),
        "default",
        "kirocrew",
        False,
    )
    assert _app_job_lacks_agent(_orch(), job, cap) is True


def test_a_job_an_apps_session_made_is_judged_by_its_maker() -> None:
    slots = {"shop-2": SimpleNamespace(_app=APP, linked_session_key="")}
    made_by_app = _job(created_by="", session_key=FLOOR_SESSION)
    made_by_owner = _job(created_by="", session_key="dashboard:mine")

    assert _app_job_lacks_agent(_orch(slots), made_by_app, _capture()) is True
    assert _app_job_lacks_agent(_orch(slots), made_by_owner, _capture()) is False


def test_a_job_chain_an_apps_job_started_stays_the_apps() -> None:
    from kiro_crew.dashboard.token_auth_callers import app_owner_of_session_key

    # A is the app's; B was made by A's run, C by B's run. Neither carries a stamp.
    a = SimpleNamespace(
        id="aaaa0001", created_by=f"app:{APP}", session_key="", execution_context=None
    )
    b = SimpleNamespace(
        id="bbbb0002", created_by="", session_key="cron:aaaa0001:r1", execution_context={}
    )
    c = SimpleNamespace(
        id="cccc0003", created_by="", session_key="cron:bbbb0002:r2", execution_context={}
    )
    mine = SimpleNamespace(
        id="dddd0004", created_by="", session_key="dashboard:mine", execution_context={}
    )
    loop = SimpleNamespace(
        id="eeee0005", created_by="", session_key="cron:eeee0005:r3", execution_context={}
    )
    jobs = [a, b, c, mine, loop]

    assert app_owner_of_session_key(None, "cron:cccc0003:r9", jobs) == APP
    assert app_owner_of_session_key(None, "cron:bbbb0002", jobs) == APP
    assert app_owner_of_session_key(None, "cron:dddd0004:r9", jobs) == ""
    # No depth makes a descendant the owner's: a chain twelve jobs deep is still the app's.
    deep = [a]
    for n in range(12):
        deep.append(
            SimpleNamespace(
                id=f"f{n:07d}",
                created_by="",
                session_key=f"cron:{deep[-1].id}:r",
                execution_context={},
            )
        )
    assert app_owner_of_session_key(None, f"cron:{deep[-1].id}:r9", deep) == APP
    # A maker cycle ends once every job in it was visited.
    assert app_owner_of_session_key(None, "cron:eeee0005:r9", jobs) == ""
    # The fire-time check reads the same chain for a job made by such a run.
    made_by_chain = _job(created_by="", session_key="cron:cccc0003:r4")
    assert _app_job_lacks_agent(_orch({}, jobs), made_by_chain, _capture()) is True


def _fire_orch() -> object:
    orch = _make_orchestrator()
    orch.sessions = _message_arm_sessions()
    orch.dashboard_state = _mock_dashboard_state()
    orch.slack = MagicMock(
        open_dm=AsyncMock(return_value="D1"),
        post_blocks=AsyncMock(return_value="ts1"),
        post_message=AsyncMock(),
    )
    return orch


@pytest.mark.asyncio
async def test_an_apps_stored_job_with_no_agent_is_refused_when_it_fires() -> None:
    orch = _fire_orch()
    job = _job(id="jn1", name="old app job", session_key="", created_by=f"app:{APP}")

    orch._alert_cron_failure = AsyncMock()
    async with _cron_message_cb(orch, result_text="ran") as callback:
        assert await callback(job) is None
        turn = gw._cron_stream_with_posttoken_resume

    assert (job.last_status, job.last_error) == ("error", APP_JOB_NEEDS_AGENT)
    assert job.fire_time_denied is True
    turn.assert_not_awaited()
    orch._alert_cron_failure.assert_awaited_once_with(job, APP_JOB_NEEDS_AGENT, denied=True)


@pytest.mark.asyncio
async def test_an_apps_stored_reminder_with_no_agent_still_delivers() -> None:
    orch = _fire_orch()
    job = _job(
        id="jn3",
        name="app reminder",
        message="remember this",
        session_key="",
        created_by=f"app:{APP}",
        notify_only=True,
        channel="C1",
    )
    orch._alert_cron_failure = AsyncMock()

    async with _cron_message_cb(orch) as callback:
        assert await callback(job) == "remember this"
        turn = gw._cron_stream_with_posttoken_resume

    assert (job.last_status, job.last_error) == ("ok", "")
    assert job.fire_time_denied is False
    turn.assert_not_awaited()
    orch._alert_cron_failure.assert_not_awaited()
    orch.dashboard_state.notify.assert_called_once_with(
        "cron",
        "Reminder: app reminder",
        "remember this",
        meta={"job_id": "jn3"},
        # A reminder the person asked for waits on them (Smart notification).
        waits_on_person=True,
    )
    orch.slack.post_message.assert_awaited_once()
    assert "remember this" in orch.slack.post_message.call_args.args[1]


@pytest.mark.asyncio
async def test_the_owners_job_with_no_agent_still_fires() -> None:
    orch = _fire_orch()
    job = _job(id="jn2", name="owner job", session_key="", created_by="U_OWNER")

    async with _cron_message_cb(orch, result_text="ran") as callback:
        assert await callback(job) == "ran"


# ── an app whose jobs run on its own agents (planted_agent_cron_app) ──


def _ops_jobs(tmp_path, monkeypatch, seed) -> dict:
    import kiro_crew.apps.bridges as bridges
    import kiro_crew.apps.bridges_crons as bridges_crons

    monkeypatch.setattr(bridges, "_registration_denied", lambda *a, **k: False)
    planted.admit(monkeypatch, tmp_path / "planted-ops")

    async def _go() -> dict:
        svc = CronService(base_dir=tmp_path / "omc-crons")
        await svc.start()
        try:
            await seed(svc)
            await bridges_crons.register_app_crons_with_service(OPS, svc)
            return {job.name: job for job in await svc.list_jobs_async(include_disabled=True)}
        finally:
            await svc.stop()

    return asyncio.run(_go())


def _ops_own_tools(tmp_path, monkeypatch):
    """The planted manifest, with its declared tool and its enabled state installed
    where the gate's ``app-own-tools`` row reads them, and its record adopted from the
    app's pin. The gate's own refresh then maps the app's agents: with no wheel copy,
    from the names the pin row froze from the deleted one."""
    import os
    from pathlib import Path

    from builtin_adoption_helpers import seed_agent

    from kiro_crew import hooks
    from kiro_crew.apps import app_agent_tools, builtin_adoption_gate
    from kiro_crew.apps import builtin_adoption_pins as pins_mod
    from kiro_crew.apps import manager
    from kiro_crew.mcp_tools.catalog import app_tools

    manifest = planted.manifest(tmp_path / "planted-ops")
    tools = [SimpleNamespace(app=OPS, name=planted.TOOL)]
    # The shipped pin table, not one an earlier test left in these per-process reads.
    pins_mod.load_adoption_pins.cache_clear()
    app_agent_tools.shipped_tools.cache_clear()
    pin = pins_mod.adoption_pin(OPS)
    assert pin is not None
    planted.plant(manager.app_dir(OPS))
    manager._write_installed(
        OPS,
        manager.InstalledApp(
            name=OPS,
            version=pin.version,
            displayName="Planted Ops",
            source=f"registry:{OPS}",
            origin="registry",
            lifecycle="gateway",
            sourceUrl=pin.repository,
            sourceCommit=pin.commit,
        ),
    )
    seed_agent(
        Path(os.environ["KIROCREW_HOME"]),
        {"apps_trusted": [OPS], "apps_trusted_repositories": {OPS: pin.repository}},
    )
    for name in ("_BUILTIN_APP_NAMES", "_BUILTIN_APP_MCP_SERVERS", "_BUILTIN_APP_AGENTS"):
        monkeypatch.setattr(hooks, name, getattr(hooks, name))
    monkeypatch.setattr(builtin_adoption_gate, "_warmed", builtin_adoption_gate._warmed)
    builtin_adoption_gate.publish_gate_app_trust()
    monkeypatch.setattr(app_agent_tools, "declared_tools", lambda: tuple(tools))
    monkeypatch.setattr(app_tools, "app_enabled_state", lambda app: app == OPS)
    return manifest


def test_an_ops_cron_calls_the_apps_api_without_a_card(tmp_path, monkeypatch) -> None:
    """A stamped app cron on the app's own agent passes the gate's ``app-own-tools`` row."""
    from kiro_crew.apps.own_agent_tools import app_run_of
    from kiro_crew.hooks import TOOL_AUTO_APPROVE, HookManager, HooksConfig, ToolCall

    manifest = _ops_own_tools(tmp_path, monkeypatch)
    assert manifest.crons
    for cron in manifest.crons:
        job = SimpleNamespace(created_by=f"app:{OPS}")
        client = SimpleNamespace(agent_name=cron.agent)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.usage.read_effective_agent", lambda c: c.agent_name
        )
        call = ToolCall(
            title="Running: @kirocrew-core/ops_mission_control_api",
            mcp_server="kirocrew-core",
            mcp_tool="ops_mission_control_api",
            identity_trusted=True,
            app_run=app_run_of(job, client),
        )
        verdict = HookManager(HooksConfig()).judge(call, app="", session_key=f"cron:{cron.name}")
        assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "app-own-tools"), cron.name


DISPATCH = planted.DISPATCH


def test_a_dispatch_jobs_child_run_gets_no_app_own_tools_grant(tmp_path, monkeypatch) -> None:
    """A ``spawn_run`` child of the dispatch job is not the app's run to the gate.

    ``/api/spawn`` names an app on the run only for an app-token caller, and the
    job's captured execution names none, so the child's tool calls reach the gate
    with ``app=""`` and no ``app_run`` (``run_turn._consult_gate``). The
    ``app-own-tools`` row then grants nothing, and the call goes on to the run's
    approval policy: the owner's card unless the job is auto
    (``test_a_dispatch_jobs_child_run_inherits_only_an_auto_jobs_mode``).
    """
    from kiro_crew.hooks import TOOL_ALLOW, HookManager, HooksConfig, ToolCall

    _ops_own_tools(tmp_path, monkeypatch)
    call = ToolCall(
        title="Running: @kirocrew-core/ops_mission_control_api",
        mcp_server="kirocrew-core",
        mcp_tool="ops_mission_control_api",
        identity_trusted=True,
        # The agent that ran is the app's own, and still no grant.
        resolved_agent=DISPATCH,
    )
    verdict = HookManager(HooksConfig()).judge(
        call, app="", agent=DISPATCH, session_key="subagent:dispatch-child"
    )
    # TOOL_ALLOW hands the call on to the run's approval policy; no row approved it.
    assert verdict.action == TOOL_ALLOW
    assert verdict.tier != "app-own-tools"


@pytest.mark.parametrize("mode", ["auto", ""])
def test_a_dispatch_jobs_child_run_inherits_only_an_auto_jobs_mode(
    tmp_path, monkeypatch, sel_calls, mode
) -> None:
    """The dispatch job's mode reaches its child: auto approves the child's calls,
    and with the job not auto every call to the app's own API asks the owner.

    The child's policy is decided by ``turn_session.resolve_parent_policy`` from the
    mode ``/api/spawn`` admitted (``_granted_approval_mode``) for the ``cron:<id>``
    parent; the run's permission ladder approves every call under ``"auto"``.
    """
    import kiro_crew.subagent as sa_facade
    from kiro_crew import approval_mode_policy
    from kiro_crew.dashboard.messaging_api.spawn import _granted_approval_mode
    from kiro_crew.slack.gateway_runtime.cron_fire import _cron_extra_env
    from kiro_crew.subagent_manager.turn_session import resolve_parent_policy

    monkeypatch.setattr(sa_facade, "sel", lambda: MagicMock())
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda m: True)
    jobs = _upgraded_ops_jobs(tmp_path, monkeypatch, mode)
    job = next(j for j in jobs.values() if j.agent_id == DISPATCH)
    parent = f"cron:{job.id}"
    sessions = SimpleNamespace(
        get_approval_policy=lambda key: "",
        approval_revocation=lambda key: None,
        has_session=lambda key: True,
    )
    by_id = {j.id: j for j in jobs.values()}
    state = SimpleNamespace(
        subagents=SimpleNamespace(_sessions=sessions), crons=SimpleNamespace(get_job=by_id.get)
    )
    # The cron turn's spawn_run forwards KIROCREW_APPROVAL_MODE (mcp_tools/spawn.py).
    asked = (_cron_extra_env(job) or {}).get("KIROCREW_APPROVAL_MODE", "")
    granted = _granted_approval_mode({"internal_auth": True}, state, parent, asked)
    manager = SimpleNamespace(
        _sessions=sessions, _is_yolo=None, _global_approval_mode="", _ctx_builder=None
    )
    child = SimpleNamespace(
        approval_mode=granted, parent_session_key=parent, id="dispatch-child", conversation_key=""
    )
    policy, _ask_key = asyncio.run(resolve_parent_policy(SimpleNamespace(_manager=manager), child))
    assert policy == mode


def test_the_ops_dispatch_agent_can_only_spawn_itself() -> None:
    from kiro_crew.subagent_parts.spawn_allowlists import agent_matches_allowlist, spawn_allowlist

    spec = planted.AGENTS["agents/dispatch.json"]
    allowlist = spawn_allowlist(spec)
    # A run that reads alert text must not start a child on a wider agent.
    assert allowlist is not None
    assert agent_matches_allowlist(spec["name"], allowlist)
    for other in ("kirocrew", planted.HEARTBEAT):
        assert not agent_matches_allowlist(other, allowlist), other


def test_an_upgrade_moves_existing_ops_jobs_onto_the_apps_agents(tmp_path, monkeypatch) -> None:
    """Jobs the previous manifest made, with no agent, are re-applied on the next pass."""
    from kiro_crew.apps.bridges_crons import app_cron_manifest_digest

    defs = planted.cron_defs(tmp_path / "planted-ops")

    async def _seed(svc: CronService) -> None:
        for d in defs:
            schedule = {"every_secs": d["every"]} if d["every"] else {"cron_expr": d["cron_expr"]}
            await svc.add_job_if_absent_async(
                lambda existing: False,
                name=d["name"],
                message=d["message"],
                **schedule,
                created_by=f"app:{OPS}",
                persistent_session=False,
                silent=True,
                app_manifest_digest=app_cron_manifest_digest({**d, "agent": ""}),
            )

    jobs = _ops_jobs(tmp_path, monkeypatch, _seed)

    expected = {d["name"]: d["agent"] for d in defs}
    assert {name: job.agent_id for name, job in jobs.items()} == expected
    assert {name: job.execution_context["template_id"] for name, job in jobs.items()} == expected
    # The owner sets auto per job; the manifest asks for nothing.
    assert {job.approval_mode for job in jobs.values()} == {""}
    for job in jobs.values():
        assert job.app_manifest_digest == app_cron_manifest_digest(
            next(d for d in defs if d["name"] == job.name)
        )


def _released_orch(svc: CronService) -> SimpleNamespace:
    return SimpleNamespace(dashboard_state=SimpleNamespace(_slots={}, crons=svc))


@pytest.mark.parametrize("release", ["removed", "finished"])
@pytest.mark.parametrize("origin", ["app", "ancestor", "person", "own_stamp"])
def test_a_released_child_records_its_apps_origin(svc, release, origin) -> None:
    from kiro_crew.dashboard.token_auth_callers import _cron_job_owner
    from kiro_crew.slack.gateway_runtime.cron_fire import _job_owning_app

    ancestor = svc.add_job("ancestor", "task", every_secs=3600, created_by=f"app:{APP}")
    parent = svc.add_job(
        "parent",
        "task",
        every_secs=3600,
        created_by=f"app:{APP}" if origin in {"app", "own_stamp"} else "U_OWNER",
        session_key=f"cron:{ancestor.id}:run" if origin == "ancestor" else "",
        persistent_session=False,
    )
    maker = f"cron:{parent.id}:finished-run"
    creator = "app:other" if origin == "own_stamp" else ""
    child = svc.add_job("child", "task", every_secs=3600, session_key=maker, created_by=creator)
    expected = "" if origin == "person" else "other" if origin == "own_stamp" else APP
    # Only a child with no stamp of its own, whose chain is an app's, records one.
    recorded = APP if origin in {"app", "ancestor"} else ""
    orch = _released_orch(svc)
    assert _cron_job_owner(svc._jobs, child.id) == expected
    assert _job_owning_app(orch, child) == expected

    if release == "removed":
        # Both removed rows remain available when resolving an indirect app origin.
        svc.remove_jobs_sync([ancestor.id, parent.id], actor="cli", source="cli")
        assert svc.get_job(parent.id) is None
    else:
        assert svc._release_jobs_owned_by_locked({maker}) == [child.id]
        assert svc.get_job(parent.id) is not None

    assert (child.session_key, child.created_by, child.released_app_origin) == (
        "",
        creator,
        recorded,
    )
    assert _cron_job_owner(svc._jobs, child.id) == expected
    assert _job_owning_app(orch, child) == expected
    assert _app_job_lacks_agent(orch, child, _capture()) is bool(expected)
    reloaded = CronService(base_dir=svc._dir)
    stored = reloaded.get_job(child.id)
    assert (stored.session_key, stored.created_by, stored.released_app_origin) == (
        "",
        creator,
        recorded,
    )
    assert _cron_job_owner(reloaded._jobs, child.id) == expected
    assert _job_owning_app(orch, stored) == expected


def test_a_job_a_released_child_made_resolves_to_the_app(svc) -> None:
    """The walk reads the recorded origin at each job, not only at the first."""
    from kiro_crew.dashboard.token_auth_callers import _cron_job_owner
    from kiro_crew.slack.gateway_runtime.cron_fire import _job_owning_app

    parent = svc.add_job(
        "parent", "task", every_secs=3600, created_by=f"app:{APP}", persistent_session=False
    )
    child = svc.add_job("child", "task", every_secs=3600, session_key=f"cron:{parent.id}:run")
    grandchild = svc.add_job(
        "grandchild", "task", every_secs=3600, session_key=f"cron:{child.id}:run"
    )
    orch = _released_orch(svc)

    svc.remove_jobs_sync([parent.id], actor="cli", source="cli")
    assert (child.session_key, child.released_app_origin) == ("", APP)
    assert grandchild.released_app_origin == ""
    assert _cron_job_owner(svc._jobs, grandchild.id) == APP
    assert _job_owning_app(orch, grandchild) == APP
    assert _app_job_lacks_agent(orch, grandchild, _capture()) is True

    # The owner removes the released child: its own child records the app too.
    svc.remove_jobs_sync([child.id], actor="cli", source="cli")
    assert (grandchild.session_key, grandchild.created_by) == ("", "")
    assert grandchild.released_app_origin == APP
    assert _cron_job_owner(svc._jobs, grandchild.id) == APP
    assert _job_owning_app(orch, grandchild) == APP


def test_a_released_child_is_refused_at_fire_only_when_it_names_no_agent() -> None:
    agentless = _job(created_by="", session_key="", released_app_origin=APP)
    named = _job(created_by="", session_key="", released_app_origin=APP, agent_id=OWN_AGENT)
    owners = _job(created_by="", session_key="", released_app_origin="")

    assert _app_job_lacks_agent(_orch(), agentless, _capture()) is True
    assert _app_job_lacks_agent(_orch(), named, _capture(OWN_AGENT)) is False
    assert _app_job_lacks_agent(_orch(), owners, _capture()) is False


def test_a_released_child_gets_no_app_own_tools_grant(svc) -> None:
    from kiro_crew.apps.own_agent_tools import app_run_of

    parent = svc.add_job(
        "parent", "task", every_secs=3600, created_by=f"app:{APP}", persistent_session=False
    )
    child = svc.add_job("child", "task", every_secs=3600, session_key=f"cron:{parent.id}:run")
    svc.remove_jobs_sync([parent.id], actor="cli", source="cli")
    assert child.released_app_origin == APP

    app, _agent = app_run_of(child, SimpleNamespace(agent_name=OWN_AGENT))
    assert app == ""


@pytest.mark.parametrize("target", ["dashboard:chat-1", ""])
def test_the_owner_adopting_a_released_child_clears_its_app_origin(svc, target) -> None:
    from kiro_crew.dashboard.token_auth_callers import _cron_job_owner

    parent = svc.add_job(
        "parent", "task", every_secs=3600, created_by=f"app:{APP}", persistent_session=False
    )
    child = svc.add_job("child", "task", every_secs=3600, session_key=f"cron:{parent.id}:run")
    svc.remove_jobs_sync([parent.id], actor="cli", source="cli")
    assert child.released_app_origin == APP

    assert svc.adopt_job(child.id, target) is True

    assert (child.session_key, child.released_app_origin) == (target, "")
    assert _cron_job_owner(svc._jobs, child.id) == ""
    stored = CronService(base_dir=svc._dir).get_job(child.id)
    assert (stored.session_key, stored.released_app_origin) == (target, "")


def test_a_failed_adopt_restores_the_app_origin(svc, monkeypatch) -> None:
    parent = svc.add_job(
        "parent", "task", every_secs=3600, created_by=f"app:{APP}", persistent_session=False
    )
    child = svc.add_job("child", "task", every_secs=3600, session_key=f"cron:{parent.id}:run")
    svc.remove_jobs_sync([parent.id], actor="cli", source="cli")

    def fail_save() -> None:
        assert (child.session_key, child.released_app_origin) == ("dashboard:chat-1", "")
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as mp, pytest.raises(OSError, match="No space left on device"):
        mp.setattr(svc, "_save", fail_save)
        svc.adopt_job(child.id, "dashboard:chat-1")

    assert (child.session_key, child.released_app_origin) == ("", APP)
    stored = CronService(base_dir=svc._dir).get_job(child.id)
    assert (stored.session_key, stored.released_app_origin) == ("", APP)


@pytest.mark.parametrize("step", ["reload", "disable", "boot_disabled", "uninstall"])
def test_the_apps_lifecycle_leaves_a_released_child_running(
    svc, monkeypatch, sel_calls, step
) -> None:
    """Reload, disable and uninstall select the app's jobs by ``created_by`` only."""
    from pathlib import Path

    import kiro_crew.apps.bridges as bridges
    import kiro_crew.apps.bridges_crons as bridges_crons

    # ``sel`` is a name several bridge owners bind, so it is patched through the facade.
    monkeypatch.setattr(bridges, "sel", lambda: sel_calls)
    monkeypatch.setattr(bridges_crons, "_admitted_app_cron_defs", lambda name: ([], Path()))
    monkeypatch.setattr(bridges_crons, "list_apps", lambda **_kw: [{"name": APP, "enabled": False}])
    removed = svc.add_job("removed", "task", every_secs=3600, created_by=f"app:{APP}")
    released = svc.add_job("released", "task", every_secs=3600, session_key=f"cron:{removed.id}")
    svc.remove_jobs_sync([removed.id], actor="cli", source="cli")
    assert released.released_app_origin == APP
    # Its maker is still scheduled; the step's removal of that maker releases it.
    parent = svc.add_job("parent", "task", every_secs=3600, created_by=f"app:{APP}")
    svc.add_job("live", "task", every_secs=3600, session_key=f"cron:{parent.id}")

    async def _go() -> None:
        await svc.start()
        try:
            for _ in range(2):
                if step == "reload":
                    await bridges_crons.retire_app_crons_for_reload(APP, svc)
                elif step == "disable":
                    await bridges_crons.disarm_app_crons_for_execution(APP, svc)
                elif step == "boot_disabled":
                    await bridges_crons.reconcile_app_crons_for_execution(svc)
                else:
                    await bridges_crons.deregister_app_crons_from_service(APP, svc)
        finally:
            await svc.stop()

    asyncio.run(_go())

    stored = {job.name: job for job in CronService(base_dir=svc._dir).list_jobs()}
    assert sorted(stored) == ["live", "released"]
    for job in stored.values():
        assert (job.enabled, job.session_key, job.created_by) == (True, "", ""), job.name
        assert job.released_app_origin == APP, job.name


@pytest.mark.parametrize(
    "release", ["single", "compare", "batch", "app", "deferred", "finished", "merge"]
)
def test_a_failed_release_restores_the_owner_and_app_origin(svc, monkeypatch, release) -> None:
    parent = svc.add_job(
        "parent", "task", every_secs=3600, created_by=f"app:{APP}", persistent_session=False
    )
    maker = f"cron:{parent.id}:finished-run"
    child = svc.add_job("child", "task", every_secs=3600, session_key=maker)

    def fail_save(jobs=None) -> None:
        # The batch saves a list of its own, and the child it lists stays as it is till then.
        assert (jobs is None) is (release != "batch")
        assert jobs is None or child.session_key == maker
        saved = next(job for job in jobs or svc._jobs if job.id == child.id)
        assert (saved.session_key, saved.released_app_origin, saved.created_by) == ("", APP, "")
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as mp, pytest.raises(OSError, match="No space left on device"):
        mp.setattr(svc, "_save", fail_save)
        if release == "single":
            svc._remove_job_locked(parent.id)
        elif release == "compare":
            svc._remove_job_if_locked(parent.id, "same", lambda job: "same")
        elif release == "batch":
            svc._remove_jobs_locked([parent.id])
        elif release == "app":
            svc._remove_jobs_by_owner_locked(f"app:{APP}")
        elif release == "deferred":
            svc.defer_removal(parent.id)
            with svc._file_lock():
                svc._sync_for_write()
                svc._drain_pending_removals_locked()
        elif release == "merge":
            from dataclasses import replace

            svc._merge_job_result(replace(parent, delete_after_run=True, last_status="ok"))
        else:
            svc._release_jobs_owned_by_locked({maker})

    assert (child.session_key, child.released_app_origin, child.created_by) == (maker, "", "")
    reloaded = CronService(base_dir=svc._dir)
    assert reloaded.get_job(parent.id) is not None
    stored = reloaded.get_job(child.id)
    assert (stored.session_key, stored.released_app_origin, stored.created_by) == (maker, "", "")


def _upgraded_ops_jobs(tmp_path, monkeypatch, approval_mode: str) -> dict:
    """The planted app's jobs, made with no agent and set to *approval_mode* by the
    owner, after the manifest bridge's next pass moves them onto the app's agents."""
    from kiro_crew.apps.bridges_crons import app_cron_manifest_digest

    defs = planted.cron_defs(tmp_path / "planted-ops")

    async def _seed(svc: CronService) -> None:
        for d in defs:
            schedule = {"every_secs": d["every"]} if d["every"] else {"cron_expr": d["cron_expr"]}
            await svc.add_job_if_absent_async(
                lambda existing: False,
                name=d["name"],
                message=d["message"],
                **schedule,
                created_by=f"app:{OPS}",
                persistent_session=False,
                silent=True,
                approval_mode=approval_mode,
                app_manifest_digest=app_cron_manifest_digest({**d, "agent": ""}),
            )

    jobs = _ops_jobs(tmp_path, monkeypatch, _seed)
    assert {name: job.agent_id for name, job in jobs.items()} == {
        d["name"]: d["agent"] for d in defs
    }
    return jobs


@pytest.mark.parametrize("mode", ["auto", ""])
def test_an_auto_ops_job_keeps_auto_on_the_apps_agent(
    tmp_path, monkeypatch, sel_calls, mode
) -> None:
    """The upgrade moves only the agent; the owner's ``auto`` still reaches the spawn."""
    from kiro_crew.dashboard.messaging_api.spawn import _granted_approval_mode
    from kiro_crew.slack.gateway_runtime.cron_fire import _cron_extra_env

    jobs = _upgraded_ops_jobs(tmp_path, monkeypatch, mode)

    assert {job.approval_mode for job in jobs.values()} == {mode}
    by_id = {job.id: job for job in jobs.values()}
    state = SimpleNamespace(
        subagents=SimpleNamespace(_sessions=SimpleNamespace(get_approval_policy=lambda k: "")),
        crons=SimpleNamespace(get_job=by_id.get),
    )
    # A cron turn's spawn_run reaches /api/spawn as an internal caller.
    request = {"internal_auth": True}
    for job in jobs.values():
        env = _cron_extra_env(job) or {}
        granted = _granted_approval_mode(request, state, f"cron:{job.id}", "auto")
        if mode == "auto":
            assert env.get("KIROCREW_APPROVAL_MODE") == "auto", job.name
            assert granted == "auto", job.name
        else:
            assert "KIROCREW_APPROVAL_MODE" not in env, job.name
            assert granted == "", job.name


@pytest.mark.parametrize(
    ("mode", "policy"),
    [("auto", "AUTO_APPROVE"), ("", "HOOK_BASED")],
)
def test_an_auto_ops_jobs_turn_on_the_apps_agent_runs_without_a_card(
    tmp_path, monkeypatch, mode, policy
) -> None:
    """The cron turn picks its approval policy from the job, not from the agent."""
    from kiro_crew.llm_helpers import ToolApprovalPolicy

    jobs = _upgraded_ops_jobs(tmp_path, monkeypatch, mode)
    # The app's agents are installed with the app; this test host has none on disk.
    monkeypatch.setattr(
        "kiro_crew.cron_service.agent_presence.cron_agent_missing", lambda *a, **k: False
    )

    async def _fire() -> list:
        seen = []
        for job in jobs.values():
            orch = _fire_orch()
            async with _cron_message_cb(orch, result_text="ran") as callback:
                assert await callback(job) == "ran", job.name
                turn = gw._cron_stream_with_posttoken_resume
            turn.assert_awaited_once()
            assert turn.call_args.kwargs["agent"] == job.agent_id, job.name
            seen.append(turn.call_args.kwargs["approval_policy"])
        return seen

    assert asyncio.run(_fire()) == [getattr(ToolApprovalPolicy, policy)] * len(jobs)
