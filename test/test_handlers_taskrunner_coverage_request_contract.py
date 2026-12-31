"""What every task-runner handler takes from a request, whatever its route.

A JSON body that is not an object is a 400 on every converted handler; a
member's file input, inline plan, from-chat plan and to-chat hand-off carry the
caller's captured execution context, not identity fields from the body, and a
restricted (incognito or temporary) inline start keeps its input in memory;
only the owner cancels the shared planning; and an exact cancel stops the task
it names, not another run whose name collides. Shared helpers live in
``handlers_taskrunner_coverage_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from app_bridges_helpers import _make_app_source, app_env_fixture  # noqa: F401 -- ``app_env``
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _body,
    _chat_state,
    _request,
    _runner,
    _state,
    _stub_sel,
)

from kiro_crew.dashboard.crew_api_app_turn import GONE_GRANT_CLAIM, LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.crew_api_owner_remote import PREFIX as OWNER_REMOTE_PREFIX
from kiro_crew.dashboard.handlers.taskrunner import (
    api_taskrunner_cancel,
    api_taskrunner_execute_plan,
    api_taskrunner_from_chat,
    api_taskrunner_plan,
    api_taskrunner_plan_cancel,
    api_taskrunner_refine,
    api_taskrunner_refine_answer,
    api_taskrunner_rename,
    api_taskrunner_retry,
    api_taskrunner_start,
    api_taskrunner_to_chat,
    api_taskrunner_update_plan,
    api_taskrunner_update_task,
)
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.taskrunner import TaskRun, TaskRunner
from kiro_crew.testing.links import make_dir_link

# These tests start runs; a new install starts with Task Runner off.
pytestmark = pytest.mark.usefixtures("task_runner_on")


class TestNonObjectBodiesAcrossConvertedHandlers:
    """Every converted handler answers 400, never 5xx, on a non-object body.

    ``[]`` / ``"s"`` / ``5`` / ``true`` / ``null`` are all VALID JSON, so
    ``request.json()`` returned them and the ``.get()`` each handler performs
    next raised ``AttributeError`` from OUTSIDE the parse ``try`` -- a 500 for
    what is really malformed client input. Enumerated rather than
    one test per handler so a handler that loses the guard fails by
    construction; the cap decision for each of these sites is recorded in
    ``_CAP_REGISTER`` in ``test_json_object_body_guard.py``.
    """

    _HANDLERS = [
        (api_taskrunner_start, {}),
        (api_taskrunner_cancel, {}),
        (api_taskrunner_rename, {"task_id": "t1"}),
        (api_taskrunner_update_task, {"task_id": "t1", "index": "0"}),
        (api_taskrunner_retry, {"task_id": "t1"}),
        (api_taskrunner_plan, {}),
        (api_taskrunner_update_plan, {"task_id": "t1"}),
        (api_taskrunner_execute_plan, {"task_id": "t1"}),
        (api_taskrunner_from_chat, {}),
        (api_taskrunner_refine, {}),
        (api_taskrunner_refine_answer, {}),
    ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], "a string", 5, 1.5, True, None], ids=repr)
    @pytest.mark.parametrize(
        "handler,match_info", _HANDLERS, ids=lambda v: getattr(v, "__name__", "")
    )
    async def test_non_object_body_is_400_not_500(
        self, handler: Any, match_info: dict[str, str], payload: Any, tmp_path: Path
    ) -> None:
        runner = _runner(tmp_path)
        runner._runs["t1"] = TaskRun(spec_path="s.md", spec_content="s", task_id="t1")
        req = _request(_state(runner), json_body=payload, match_info=match_info, body_present=True)
        resp = await handler(req)
        assert resp.status == 400, f"{handler.__name__} on {payload!r}: expected 400"
        assert _body(resp)["code"] == "body_not_object", handler.__name__


def _member_execution(mode="persistent"):
    return ExecutionContext(
        "alice", MemoryStoreRef("alice-store", "alice"), "member", "kirocrew", mode
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [api_taskrunner_start, api_taskrunner_plan])
async def test_member_file_input_uses_ordinary_path_validation(tmp_path, handler):
    runner = _runner(tmp_path)
    runner._capture_execution.return_value = _member_execution()
    runner.plan.return_value = TaskRun("", "", task_id="new-plan")
    spec = tmp_path / "task.md"
    spec.write_text("work", encoding="utf-8")
    request = _request(
        _state(runner), json_body={"source": "file", "spec": str(spec)}, session="dashboard:alice"
    )
    request["internal_auth"] = True
    request["peer_verified"] = True  # the transport attests the session it names
    response = await handler(request)
    assert response.status == 200
    method = runner.start_background if handler is api_taskrunner_start else runner.plan
    assert method.await_args.kwargs["execution_context"] == _member_execution()


@pytest.mark.asyncio
async def test_a_start_answers_the_folder_the_run_works_in(tmp_path):
    runner = _runner(tmp_path)
    work = str(tmp_path / "work" / "task")
    runner._runs["tid-1"] = TaskRun("", "", task_id="tid-1", work_dir=work)
    spec = tmp_path / "task.md"
    spec.write_text("work", encoding="utf-8")
    response = await api_taskrunner_start(_request(_state(runner), json_body={"spec": str(spec)}))
    assert response.status == 200
    assert json.loads(response.body)["work_dir"] == work


@pytest.mark.asyncio
async def test_a_spec_s_sent_text_is_what_runs_and_its_path_only_names_it(tmp_path):
    spec = tmp_path / "spec.md"
    spec.write_text("what the gateway would read")
    runner = _runner(tmp_path)
    body = {"spec": os.path.realpath(spec), "content": "what the chat read"}
    response = await api_taskrunner_start(_request(_state(runner), json_body=body))
    assert response.status == 200
    call = runner.start_background.await_args
    assert call.kwargs["input_content"] == "what the chat read"
    assert Path(call.args[0]).name == "spec.md"


@pytest.mark.asyncio
async def test_a_sent_spec_whose_path_now_leads_elsewhere_is_refused(tmp_path):
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "spec.md").write_text("x")
    make_dir_link(tmp_path / "read", tmp_path / "other")
    runner = _runner(tmp_path)
    was_read = os.path.join(os.path.realpath(tmp_path), "read", "spec.md")
    body = {"spec": was_read, "content": "what the chat read"}
    response = await api_taskrunner_start(_request(_state(runner), json_body=body))
    assert response.status == 400
    runner.start_background.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, status",
    [("made up", 400), ("a folder", 400), ("protected", 403), ("other name of a file", 403)],
)
async def test_a_sent_spec_s_path_gets_the_gateway_s_own_checks(
    tmp_path, monkeypatch, case, status
):
    """The path is only a name: sending the text with it proves nothing about it."""
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    protected = home / ".aws" / "credentials"
    protected.write_text("x")
    other_name = tmp_path / "spec.md"
    if case == "other name of a file":  # A second link alone is refused, so only here.
        os.link(protected, other_name)
    path = {
        "made up": tmp_path / "none" / "spec.md",
        "a folder": home,
        "protected": protected,
        "other name of a file": other_name,
    }[case]
    runner = _runner(tmp_path)
    body = {"spec": os.path.realpath(path), "content": "what the chat read"}
    response = await api_taskrunner_start(_request(_state(runner), json_body=body))
    assert response.status == status
    runner.start_background.assert_not_awaited()
    assert not list(tmp_path.rglob("TASK_PROGRESS.md"))


@pytest.mark.asyncio
async def test_a_spec_s_sent_text_must_be_a_string(tmp_path):
    runner = _runner(tmp_path)
    body = {"spec": "__inline__:# t", "content": ["x"]}
    response = await api_taskrunner_start(_request(_state(runner), json_body=body))
    assert response.status == 400
    runner.start_background.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_restricted_inline_start_keeps_input_in_memory(tmp_path, mode):
    runner = _runner(tmp_path)
    runner._capture_execution.return_value = _member_execution(mode)
    response = await api_taskrunner_start(
        _request(_state(runner), json_body={"spec": "__inline__:restricted body"})
    )
    assert response.status == 200
    assert runner.start_background.await_args.kwargs["input_content"] == "restricted body"
    assert not list(tmp_path.rglob("TASK_*.md"))


@pytest.mark.asyncio
async def test_inline_plan_uses_authenticated_origin_and_captured_context(tmp_path):
    runner = _runner(tmp_path)
    runner._capture_execution.return_value = _member_execution()
    runner.plan.return_value = TaskRun("", "", task_id="new-plan")
    request = _request(
        _state(runner),
        session="dashboard:alice",
        json_body={"input": "plan", "session_key": "dashboard:bob", "memory_store": "bob-store"},
    )
    request["internal_auth"] = True
    request["peer_verified"] = True  # the transport attests the session it names
    response = await api_taskrunner_plan(request)
    assert response.status == 200
    assert runner.plan.await_args.kwargs["session_key"] == "dashboard:alice"
    assert runner.plan.await_args.kwargs["execution_context"] == _member_execution()


@pytest.mark.asyncio
async def test_from_chat_owns_context_before_runtime_binding(tmp_path):
    runner = _runner(tmp_path)
    execution = _member_execution()
    runner._capture_execution.return_value = execution
    runner.update_plan.side_effect = lambda task_id, steps: runner._runs[task_id]
    request = _request(
        _state(runner),
        session="dashboard:alice",
        json_body={"steps": [{"title": "step"}], "session_key": "dashboard:bob"},
    )
    request["internal_auth"] = True
    request["peer_verified"] = True  # the transport attests the session it names
    response = await api_taskrunner_from_chat(request)
    assert response.status == 200
    task_id = _body(response)["task_id"]
    run = runner._runs[task_id]
    assert run.execution_context == execution
    runner._bind_run_execution.assert_awaited_once_with(run, f"taskrunner:{task_id}:runtime")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["planned", "completed"])
async def test_task_to_chat_uses_owning_record_without_runtime_session(tmp_path, status):
    from kiro_crew.execution_context import read_session_execution

    runner = _runner(tmp_path)
    execution = _member_execution()
    runner._runs["member-run"] = TaskRun(
        "s.md", "material", task_id="member-run", status=status, execution_context=execution
    )
    runner.plan_to_chat_context.return_value = "plan"
    state = _chat_state(runner)
    slot = state.get_or_create_slot.return_value

    def create(*args, **kwargs):
        assert read_session_execution(kwargs["linked_session_key"]) == execution
        assert kwargs["memory_mode"] == execution.memory_mode
        return slot

    state.get_or_create_slot.side_effect = create
    slot.append.side_effect = lambda *args, **kwargs: (
        None if slot.memory_store == "alice-store" else pytest.fail("unbound append")
    )
    with patch("kiro_crew.dashboard.chat._run_chat", AsyncMock()) as chat:
        response = await api_taskrunner_to_chat(
            _request(state, match_info={"task_id": "member-run"})
        )
        # flake-ok: the background task runs the patched AsyncMock _run_chat and ends on its first pass
        await asyncio.gather(*list(state._background_tasks))
    assert response.status == 200
    chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_internal_caller_cannot_cancel_shared_planning(tmp_path):
    runner = _runner(tmp_path)
    request = _request(_state(runner))
    request["internal_auth"] = True
    response = await api_taskrunner_plan_cancel(request)
    assert response.status == 403
    runner.cancel_plan.assert_not_called()


@pytest.mark.asyncio
async def test_owner_can_cancel_shared_planning(tmp_path):
    runner = _runner(tmp_path)
    response = await api_taskrunner_plan_cancel(_request(_state(runner)))
    assert response.status == 200
    runner.cancel_plan.assert_called_once_with()


def test_exact_task_cancel_does_not_follow_another_runs_colliding_name():
    from kiro_crew.taskrunner import TaskRunner

    runner = object.__new__(TaskRunner)
    own = TaskRun(spec_path="own", spec_content="", task_id="own-id", status="running")
    peer = TaskRun(
        spec_path="peer", spec_content="", task_id="peer-id", name="own-id", status="running"
    )
    runner._runs = {"own-id": own, "peer-id": peer}
    runner._tasks = {}
    runner.cancel("own-id", exact=True)
    assert own.status == "cancelling"
    assert peer.status == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", [5, ["a"], {"a": 1}], ids=["int", "list", "dict"])
async def test_start_answers_a_non_string_spec_with_a_coded_400(tmp_path, spec):
    """A truthy non-string spec is a coded 400, not a 500 from ``.startswith``."""
    runner = _runner(tmp_path)
    resp = await api_taskrunner_start(_request(_state(runner), json_body={"spec": spec}))
    assert resp.status == 400
    assert _body(resp) == {"error": "spec must be a string", "code": "invalid_field_type"}
    runner.start_background.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"spec": ""}, {"spec": None}, {"spec": 0}])
async def test_start_keeps_the_missing_or_blank_spec_answer(tmp_path, body):
    resp = await api_taskrunner_start(_request(_state(_runner(tmp_path)), json_body=body))
    assert resp.status == 400
    assert _body(resp) == {"error": "spec path required"}


# ── An app caller names only its own agents ──

#: The name the app bridge keeps for ``exampleapp``'s agent, in ``exampleapp--helper.json``.
_OWN_AGENT = "helper"
#: Seconds a wait that only the handler under test can end may take. A lost-run guard, not a
#: budget: a broken wait fails at its own line, far under the suite ``--timeout``.
_BOUND = 30
#: The body ``task_run`` posts: it never names an agent.
_TASK_RUN_BODY = {"spec": "__inline__:# t", "name": "", "source": "mcp", "memory_default": True}
#: Handler, its match info, the rest of a good body, and the runner method it reaches.
_AGENT_ROUTES = [
    pytest.param(api_taskrunner_start, {}, {"spec": "__inline__:# t"}, "start_background"),
    pytest.param(api_taskrunner_plan, {}, {"input": "plan"}, "plan"),
    pytest.param(api_taskrunner_execute_plan, {"task_id": "p1"}, {}, "execute_plan"),
]
_agent_routes = pytest.mark.parametrize(
    "handler,match_info,body,method", _AGENT_ROUTES, ids=["start", "plan", "execute"]
)


@pytest.fixture
def denials():
    """The SEL sink an app-isolation refusal is filed through, as a recorder."""
    with patch("kiro_crew.dashboard.slot_ownership.sel") as sel:
        yield sel.return_value.log_api_access


@pytest.fixture
def allows():
    """The SEL sink an app's allowed agent is filed through, as a recorder."""
    with patch("kiro_crew.dashboard.handlers.taskrunner._sel") as sel:
        yield sel.return_value.log_api_access


@pytest.fixture
def app_agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, denials) -> Path:
    """A temp user agents folder, named as the app bridge writes (``<app>--<agent>.json``)."""
    from kiro_crew import agent as agent_mod
    from kiro_crew import agent_spec_pins
    from kiro_crew.config import paths

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent_spec_pins, "spec_pins", dict)  # no pins, unless a test sets one
    for hook, value in ((paths, lambda: agents), (agent_mod, lambda: agents)):
        monkeypatch.setattr(hook, "kiro_agents_dir", value)
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", None)
    specs = {"kirocrew": "kirocrew", "exampleapp--helper": "helper", "otherapp--x": "x"}
    for file, name in specs.items():
        (agents / f"{file}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    return agents


#: What each installed app ships: an agent file's stem and the ``name`` it declares, if any.
_SHIPPED = {
    "exampleapp": {"helper": None, "named": "named", "foo": "exampleapp--foo"},
    "otherapp": {"x": "x", "nb": None},
}


@pytest.fixture
def installed_apps(app_env, app_agents: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The agents folder after the real app bridge installed ``exampleapp`` and ``otherapp``."""
    from taskrunner_switch_helpers import turn_task_runner_on

    from kiro_crew.apps import bridges
    from kiro_crew.apps.manager import enable_app, install_app

    turn_task_runner_on()  # ``app_env`` moved the data home, and the switch lives there
    monkeypatch.setattr(bridges, "KIRO_AGENTS_DIR", app_agents)
    for stale in app_agents.glob("*--*.json"):
        stale.unlink()  # only what the bridge files below is an app's
    for app, shipped in _SHIPPED.items():
        paths = [f"agents/{stem}.json" for stem in shipped]
        src = _make_app_source(app_agents.parent, name=app, agents=paths, crons=[])
        for path, name in zip(paths, shipped.values(), strict=True):
            (src / path).write_text(json.dumps({"name": name} if name else {}), encoding="utf-8")
        install_app(src)
        enable_app(app)
        bridges.register_app(app)
    by_hand = {
        "ownerbot": "ownerbot",
        "exampleapp--notes": "notes",
        "exampleapp--secret": "topsecret",
    }
    for stem, name in {**by_hand, "exampleapp--handmade": None}.items():  # the owner's own files
        spec = json.dumps({"name": name} if name else {})
        (app_agents / f"{stem}.json").write_text(spec, encoding="utf-8")
    return app_agents


def _app_route_request(
    tmp_path: Path, match_info: dict[str, str], body: dict[str, Any], app: str = "exampleapp"
) -> tuple[Any, Any]:
    """A request from *app* carrying *body*, and the runner its handler would reach."""
    runner = _runner(tmp_path)
    runner.plan.return_value = TaskRun("", "", task_id="new-plan")
    return _request(_state(runner), match_info=match_info, json_body=body, request_app=app), runner


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize(
    "agent",
    ["x", "kirocrew", "none", f" {_OWN_AGENT}", " ", "\t", [_OWN_AGENT], False, 0, []],
    ids=repr,
)
async def test_an_app_that_names_an_agent_that_is_not_its_own_is_refused(
    tmp_path, app_agents, denials, allows, handler, match_info, body, method, agent
):
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": agent})
    resp = await handler(req)
    assert resp.status == 403
    assert _body(resp) == {
        "error": "an app may name only its own agents, by their declared name; a begun run keeps its own",
        "code": "not_own_agent",
    }
    getattr(runner, method).assert_not_awaited()
    assert not list(tmp_path.rglob("TASK_*.md"))
    denials.assert_called_once()
    row = denials.call_args.kwargs
    operation = "taskrunner." + method.split("_")[0]
    assert (row["caller"], row["operation"], row["outcome"]) == ("exampleapp", operation, "denied")
    allows.assert_not_called()


@pytest.mark.asyncio
@_agent_routes
async def test_an_app_that_names_its_own_agent_is_served(
    tmp_path, app_agents, denials, allows, handler, match_info, body, method
):
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": _OWN_AGENT})
    resp = await handler(req)
    assert resp.status == 200
    assert getattr(runner, method).await_args.kwargs["agent"] == _OWN_AGENT
    denials.assert_not_called()
    row = {"caller": "exampleapp", "operation": "taskrunner." + method.split("_")[0]}
    row |= {"outcome": "allowed", "source": "app_isolation", "resources": f"agent={_OWN_AGENT}"}
    allows.assert_called_once_with(**row)


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize(
    "twin,pin,status",
    [
        ("helper.json", "helper.json", 403),
        ("helper.json", "exampleapp--helper.json", 200),
        ("helper.json", None, 403),
        ("helper.json", "gone.json", 403),
        ("aaa--helper.json", "aaa--helper.json", 403),
        ("aaa--helper.json", "exampleapp--helper.json", 200),
    ],
)
async def test_the_own_agent_is_judged_by_the_file_a_step_session_loads(
    tmp_path, app_agents, monkeypatch, denials, handler, match_info, body, method, twin, pin, status
):
    (app_agents / twin).write_text(json.dumps({"name": "helper", "x": 1}), "utf-8")
    pins = {_OWN_AGENT: pin} if pin else {}
    monkeypatch.setattr("kiro_crew.agent_spec_pins.spec_pins", lambda: dict(pins))
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": _OWN_AGENT})
    resp = await handler(req)
    assert resp.status == status
    assert getattr(runner, method).await_count == (status == 200)
    assert denials.call_count == (status == 403)


def _execute_on(runner: Any, status: str, saved: str, app: str = "exampleapp") -> Any:
    """*app*'s execute naming ``helper``, on *runner*'s run ``p1`` in *status* saved with *saved*."""
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status=status, agent=saved)
    body = {"agent": _OWN_AGENT}
    return _request(_state(runner), match_info={"task_id": "p1"}, json_body=body, request_app=app)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "cancelled", "failed", "planned"])
@pytest.mark.parametrize("saved", ["x", "", _OWN_AGENT])
@pytest.mark.parametrize("app", ["exampleapp", ""], ids=["app", "owner"])
async def test_an_app_resumes_a_begun_run_only_on_the_agent_it_keeps(
    tmp_path, app_agents, allows, denials, status, saved, app
):
    runner = _runner(tmp_path)
    resp = await api_taskrunner_execute_plan(_execute_on(runner, status, saved, app))
    served = not app or status == "planned" or saved == _OWN_AGENT
    assert resp.status == (200 if served else 403)
    assert runner.execute_plan.await_count == served
    assert (allows.call_count, denials.call_count) == (bool(app) and served, not served)


async def _reached(point: asyncio.Event, call: "asyncio.Future[Any]") -> None:
    """Wait until *call* reaches *point*; a call that ended or hung before it fails here."""
    try:
        await asyncio.wait_for(point.wait(), _BOUND)
    except TimeoutError:
        call.cancel()
        seen = (await asyncio.wait_for(asyncio.gather(call, return_exceptions=True), _BOUND))[0]
        pytest.fail(
            f"execute never reached the start reservation: {getattr(seen, 'status', seen)!r}"
        )


@pytest.mark.asyncio
async def test_a_planned_run_cancelled_while_an_app_execute_waits_is_not_resumed(
    tmp_path, app_agents, allows, denials
):
    """Execute waits on the runner's start lock while a cancel of the planned run ends."""
    runner = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    req = _execute_on(runner, "planned", "x")
    run, reserve, waiting = runner._runs["p1"], runner._reserve_start, asyncio.Event()

    async def _reserve(task_id: str, *args: object, **kwargs: object) -> None:
        waiting.set()
        await reserve(task_id, *args, **kwargs)

    runner._reserve_start = _reserve
    async with runner._start_lock:
        call = asyncio.ensure_future(api_taskrunner_execute_plan(req))
        await _reached(waiting, call)
        run.status = "cancelled"  # what an ended cancel leaves; the real one takes this lock
    resp = await asyncio.wait_for(call, _BOUND)
    assert (resp.status, _body(resp)["code"]) == (403, "not_own_agent")
    assert (run.status, run.agent) == ("cancelled", "x")
    assert not runner._start_ids_in_flight and not runner._tasks
    assert (allows.call_count, denials.call_count) == (0, 1)


_ENDS = {  # every way an app's execute can end once its agent passed the check: what it gets
    "started": 200,
    "runner-full": 400,
    "not-startable": 400,
    "not-found": 400,
    "runner-refuses-the-start": 400,
    "not-admitted": 429,
    "replayed": 202,
    "sink-down": 200,
    "agent-refused": 403,
    "attach-fails": OSError,
    "admission-raises": RuntimeError,
    "cancelled": asyncio.CancelledError,
    "cleanup-cancelled": asyncio.CancelledError,
    "agent-refused-then-cleanup-cancelled": asyncio.CancelledError,
    "cancelled-while-the-row-waits": asyncio.CancelledError,
    "cancelled-during-the-check": asyncio.CancelledError,
    "agent-refused-at-the-check-then-cancelled": asyncio.CancelledError,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_ENDS))
async def test_an_app_execute_that_passed_the_check_files_exactly_one_row(
    tmp_path, app_agents, allows, denials, case
):
    """One row whatever the exit: the denial when the runner refuses the agent, else the allow."""
    runner = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    begun, refused, real = case == "not-startable", "agent-refused" in case, asyncio.to_thread
    status = "running" if begun else "paused" if refused else "planned"
    req = _execute_on(runner, status, _OWN_AGENT if begun else "x")
    if case == "not-found":
        del runner._runs["p1"]
    if case == "agent-refused-at-the-check-then-cancelled":
        (app_agents / "exampleapp--helper.json").unlink()  # the proof now refuses the name
    if case in ("runner-full", "cleanup-cancelled"):
        runner._tasks = {str(n): MagicMock(done=lambda: False) for n in range(9)}
    if case == "runner-refuses-the-start":
        runner._start_ids_in_flight.add("p1")
    allows.side_effect = RuntimeError("sink down") if case == "sink-down" else None
    slot = AsyncMock(rejected=case == "not-admitted", replayed=case == "replayed", work=None)
    slot.refusal_response = MagicMock(return_value=web.json_response({}, status=429))
    slot.attach_child.side_effect = OSError() if case == "attach-fails" else None
    slot.abandon.side_effect = asyncio.CancelledError() if "cleanup-cancelled" in case else None
    raised = {"admission-raises": RuntimeError(), "cancelled": asyncio.CancelledError()}.get(case)
    route, replay = "kiro_crew.dashboard.handlers.taskrunner", web.json_response({}, status=202)
    admit = AsyncMock(return_value=slot, side_effect=raised)

    async def _to_thread(func: Any, *args: Any) -> Any:
        name = getattr(func, "__name__", "")
        at_row = case == "cancelled-while-the-row-waits" and name == "_agent_row"
        if at_row or ("the-check" in case and name == "_foreign_agent_reason"):
            call.cancel()  # the request is cancelled while this hop still waits for a worker
            await asyncio.sleep(0)
        return await real(func, *args)

    with (
        patch(
            "kiro_crew.taskrunner.asyncio.create_task", side_effect=lambda c: MagicMock(c.close())
        ),
        patch(f"{route}._admit_existing_run", admit),
        patch(f"{route}._link_existing_run", AsyncMock(return_value=None)),
        patch(
            "kiro_crew.shared_crew.admission_entry.background_replay_response", return_value=replay
        ),
        patch(
            f"{route}._kept_agent", return_value=None
        ),  # the first read passes: the runner decides
        patch("asyncio.to_thread", _to_thread),
    ):
        call = asyncio.ensure_future(api_taskrunner_execute_plan(req))
        try:
            end: Any = (await asyncio.wait_for(call, _BOUND)).status
        except (OSError, RuntimeError, asyncio.CancelledError) as exc:
            end = type(exc)
    assert end == _ENDS[case]
    assert (allows.call_count, denials.call_count) == ((0, 1) if refused else (1, 0))
    assert admit.await_count == ("the-check" not in case)  # a cancel at the check ends there


#: The three ways a body names no agent.
_no_agent = pytest.mark.parametrize(
    "named", [{}, {"agent": ""}, {"agent": None}], ids=["absent", "", "null"]
)
#: App claims that start with a Crew API prefix: of a local grant and of the owner's remote
#: credential, and each prefix alone. A request under one is not judged for naming no agent.
_CREW_API_CLAIMS = [
    pytest.param(LOCAL_GRANT_APP_PREFIX + "g1", id="grant"),
    pytest.param(GONE_GRANT_CLAIM, id="grant-unnamed"),
    pytest.param(OWNER_REMOTE_PREFIX + "r1", id="owner-remote"),
    pytest.param(LOCAL_GRANT_APP_PREFIX, id="grant-prefix-alone"),
    pytest.param(OWNER_REMOTE_PREFIX, id="owner-remote-prefix-alone"),
]
#: Claims that start with no Crew API prefix, seven of them look-alikes of one: all are judged.
_JUDGED_CLAIMS = ["exampleapp", "x:y", "local-grant", "owner-remote-x", "LOCAL-GRANT:g1"]
_JUDGED_CLAIMS += ["Owner-Remote:r1", " local-grant:g1", "\towner-remote:r1", "x-owner-remote:r1"]


def _no_agent_refused(resp: Any, denials: Any, operation: str, app: str = "exampleapp") -> None:
    """*resp* is the 403 of an installed app that named no agent, with its one denied row."""
    assert resp.status == 403
    assert _body(resp) == {
        "error": "an app's Task Runner work must name one of the app's own agents; "
        "without one it would run on the owner's default agent",
        "code": "app_agent_required",
    }
    denials.assert_called_once()
    row = denials.call_args.kwargs
    assert (row["caller"], row["operation"], row["outcome"]) == (app, operation, "denied")
    assert (row["source"], row["error"]) == ("app_isolation", f"app {app!r} named no agent")


@pytest.mark.asyncio
@_agent_routes
@_no_agent
@pytest.mark.parametrize("claim", _JUDGED_CLAIMS, ids=repr)
async def test_an_app_that_names_no_agent_is_refused(
    tmp_path, app_agents, denials, allows, handler, match_info, body, method, named, claim
):
    """Its work would run on the owner's default agent: nothing starts and nothing is written."""
    req, runner = _app_route_request(tmp_path, match_info, {**body, **named}, claim)
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status="planned")
    resp = await handler(req)
    _no_agent_refused(resp, denials, "taskrunner." + method.split("_")[0], claim)
    getattr(runner, method).assert_not_awaited()
    assert not list(tmp_path.rglob("TASK_*.md"))
    allows.assert_not_called()


def _run_route_request(
    runner: Any, route: str, status: str, kept: Any, app: str, named: dict[str, Any]
) -> tuple[Any, Any, Any]:
    """*app*'s execute or retry of *runner*'s run ``p1`` in *status* keeping *kept*: the
    handler, its request and the runner method it reaches."""
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status=status, agent=kept)
    state, to = _state(runner), {"task_id": "p1"}
    req = _request(state, match_info=to, json_body=named, request_app=app or "")
    if route == "execute":
        return api_taskrunner_execute_plan, req, runner.execute_plan
    return api_taskrunner_retry, req, runner.retry_from_task


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["execute", "retry"])
@pytest.mark.parametrize("status", ["planned", "paused", "cancelled", "failed"])
@pytest.mark.parametrize("kept", ["", None, _OWN_AGENT, "x"], ids=repr)
@pytest.mark.parametrize("app", ["exampleapp", ""], ids=["app", "owner"])
@_no_agent
async def test_an_app_that_names_no_agent_runs_only_a_run_that_keeps_one(
    tmp_path, app_agents, allows, denials, route, status, kept, app, named
):
    """Execute and retry run the agent the run keeps: an app's are refused when it keeps none."""
    handler, req, reached = _run_route_request(_runner(tmp_path), route, status, kept, app, named)
    resp = await handler(req)
    if app and not kept:
        _no_agent_refused(resp, denials, f"taskrunner.{route}")
        reached.assert_not_awaited()
    else:
        assert resp.status == 200
        reached.assert_awaited_once()
        if route == "retry":
            assert reached.await_args.args == ("p1", 1)
        else:  # the runner gets what the body named and no ``app_agent``: the run's own agent runs
            assert reached.await_args.args == ("p1",)
            assert reached.await_args.kwargs["agent"] == named.get("agent", "")
            assert "app_agent" not in reached.await_args.kwargs
        denials.assert_not_called()
    allows.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["execute", "retry"])
async def test_an_app_that_names_no_agent_and_no_run_is_the_runners_to_answer(
    tmp_path, app_agents, denials, route
):
    """A reference to no run is not judged: the runner answers it, as before."""
    runner = _runner(tmp_path)
    handler, req, reached = _run_route_request(
        runner, route, "planned", _OWN_AGENT, "exampleapp", {}
    )
    del runner._runs["p1"]
    reached.side_effect = ValueError("Run p1 not found")
    resp = await handler(req)
    assert (resp.status, _body(resp)) == (400, {"error": "Run p1 not found"})
    reached.assert_awaited_once()
    denials.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", _JUDGED_CLAIMS, ids=repr)
async def test_an_app_retry_by_a_runs_name_is_judged_by_the_run_it_names(
    tmp_path, app_agents, denials, claim
):
    runner = _runner(tmp_path)
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status="failed", name="nightly")
    req = _request(_state(runner), match_info={"task_id": "nightly"}, request_app=claim)
    resp = await api_taskrunner_retry(req)
    _no_agent_refused(resp, denials, "taskrunner.retry", claim)
    runner.retry_from_task.assert_not_awaited()


async def _answer(handler: Any, req: Any, claim: Any) -> Any:
    """*handler*'s answer to *req*; for *claim* ``None`` as the person's own CLI on the host."""
    if claim is not None:
        return await handler(req)
    del req["app"]
    req["internal_auth"] = True
    with patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", return_value=True):
        return await handler(req)


@pytest.mark.asyncio
@_agent_routes
@_no_agent
@pytest.mark.parametrize("claim", ["", None, *_CREW_API_CLAIMS], ids=repr)
async def test_a_claim_that_is_not_judged_names_no_agent_as_before(
    tmp_path, app_agents, denials, allows, handler, match_info, body, method, named, claim
):
    """Not judged: the owner's empty claim, no claim at all, and a claim with a Crew API prefix."""
    req, runner = _app_route_request(tmp_path, match_info, {**body, **named}, app=claim or "")
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status="planned")
    resp = await _answer(handler, req, claim)
    assert resp.status == 200
    assert getattr(runner, method).await_args.kwargs["agent"] == named.get("agent", "")
    denials.assert_not_called()
    allows.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", ["", None, *_CREW_API_CLAIMS], ids=repr)
@pytest.mark.parametrize("status", ["planned", "failed"])
async def test_a_retry_under_a_claim_that_is_not_judged_is_served_as_before(
    tmp_path, app_agents, denials, allows, claim, status
):
    handler, req, reached = _run_route_request(_runner(tmp_path), "retry", status, "", claim, {})
    resp = await _answer(handler, req, claim)
    assert resp.status == 200
    reached.assert_awaited_once_with("p1", 1)
    denials.assert_not_called()
    allows.assert_not_called()


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("claim", _CREW_API_CLAIMS)
@pytest.mark.parametrize("agent", ["kirocrew", "x", " "], ids=repr)
async def test_a_claim_that_is_not_judged_for_naming_none_is_judged_for_the_agent_it_names(
    tmp_path, app_agents, denials, allows, handler, match_info, body, method, claim, agent
):
    """A claim with a Crew API prefix has no agent of its own: a name is refused, as before."""
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": agent}, app=claim)
    resp = await handler(req)
    assert (resp.status, _body(resp)["code"]) == (403, "not_own_agent")
    getattr(runner, method).assert_not_awaited()
    denials.assert_called_once()
    allows.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [" ", "\t"], ids=repr)
async def test_a_blank_agent_name_is_a_name_on_a_run_that_keeps_an_agent(
    tmp_path, app_agents, agent
):
    """Blank is not "no agent": the run's kept agent does not run, the name is refused."""
    run = (_runner(tmp_path), "execute", "planned", _OWN_AGENT, "exampleapp", {"agent": agent})
    handler, req, reached = _run_route_request(*run)
    resp = await handler(req)
    assert (resp.status, _body(resp)["code"]) == (403, "not_own_agent")
    reached.assert_not_awaited()


_HANDLERS = "kiro_crew.dashboard.handlers.taskrunner"
_OUTSIDE = {"source": "file", "spec": "../../etc/passwd"}


def _full() -> AsyncMock:
    """Fair admission with no room, as a recorder: awaited, it refuses."""
    slot = AsyncMock(rejected=True)
    slot.refusal_response = MagicMock(return_value=web.json_response({}, status=429))
    return AsyncMock(return_value=slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("handler,match_info,body,method", _AGENT_ROUTES[:2], ids=["start", "plan"])
@pytest.mark.parametrize("over", [{}, {"spec": ""}, _OUTSIDE], ids=["good", "no-spec", "outside"])
async def test_start_and_plan_refuse_an_app_that_names_no_agent_before_every_other_refusal(
    tmp_path, app_agents, denials, handler, match_info, body, method, over
):
    """Before the spec checks, the Task Runner switch and fair admission; its row off the loop."""
    off = AsyncMock(return_value=web.json_response({"code": "app_disabled"}, status=409))
    admit, threads = _full(), []
    denials.side_effect = lambda **_: threads.append(threading.get_ident())
    start = "kiro_crew.shared_crew.admission_entry.admit_background_run"  # start's admission
    plan = "kiro_crew.shared_crew.turn_gate.run_admitted_or_raise"  # plan's own
    with patch(f"{_HANDLERS}._task_runner_disabled", off), patch(start, admit), patch(plan, admit):
        resp = await handler(_app_route_request(tmp_path, match_info, {**body, **over})[0])
    _no_agent_refused(resp, denials, "taskrunner." + method.split("_")[0])
    assert (off.await_count, admit.await_count) == (0, 0)
    assert threads and threading.get_ident() not in threads


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["execute", "retry"])
@pytest.mark.parametrize(
    "first", ["switch-off", "another-sessions-run", "body-not-json", "no-room"]
)
async def test_where_the_refusal_of_an_app_that_names_no_agent_sits_on_execute_and_retry(
    tmp_path, app_agents, denials, route, first
):
    """After the Task Runner switch and the run's ownership check, which answer first as before;
    before fair admission, and on retry before the body is read (execute reads the agent from it).
    """
    runner, admit, threads = _runner(tmp_path), _full(), []
    denials.side_effect = lambda **_: threads.append(threading.get_ident())
    status = "planned" if route == "execute" else "failed"
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status=status)
    sent = {"raw_json_error": True} if first == "body-not-json" else {"json_body": {}}
    req = _request(_state(runner), match_info={"task_id": "p1"}, request_app="exampleapp", **sent)
    earlier = web.json_response({"code": first}, status=409)
    off = AsyncMock(return_value=earlier if first == "switch-off" else None)
    owned = AsyncMock(return_value=earlier if first == "another-sessions-run" else None)
    with (
        patch(f"{_HANDLERS}._task_runner_disabled", off),
        patch(f"{_HANDLERS}._foreign_run_refusal", owned),
        patch(f"{_HANDLERS}._admit_existing_run", admit),
    ):
        handler = api_taskrunner_execute_plan if route == "execute" else api_taskrunner_retry
        resp = await handler(req)
    if first in ("switch-off", "another-sessions-run"):
        assert resp is earlier
        denials.assert_not_called()
    elif first == "body-not-json" and route == "execute":
        assert (resp.status, _body(resp)["code"]) == (400, "invalid_json")
        denials.assert_not_called()
    else:
        _no_agent_refused(resp, denials, f"taskrunner.{route}")
        assert threads and threading.get_ident() not in threads
    admit.assert_not_awaited()


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("internal", [False, True], ids=["dashboard-owner", "internal-as-person"])
async def test_a_caller_with_no_app_claim_names_any_agent(
    tmp_path, app_agents, handler, match_info, body, method, internal, monkeypatch
):
    """The owner's dashboard holds an empty claim; an internal caller acting as the person holds none."""
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": "x"}, app="")
    if internal:
        del req["app"]
        req["internal_auth"] = True
        # The person's own CLI, on the host: main holds a caller the kernel places off it to its runs.
        on_host = "kiro_crew.dashboard.token_auth_sessionless._caller_on_host"
        monkeypatch.setattr(on_host, lambda request: True)
    resp = await handler(req)
    assert resp.status == 200
    assert getattr(runner, method).await_args.kwargs["agent"] == "x"


#: Names ``exampleapp`` sends, and whether each is its own. ``helper`` is the nameless spec's
#: bare stem: the resolver picks no file for it, so only the filed stem reaches that agent.
#: The last four reach the owner's hand-made files under the app's prefix: they run, as on main.
_OWN = (
    "named exampleapp--named exampleapp--helper exampleapp--foo exampleapp--exampleapp--foo "
    "notes exampleapp--notes exampleapp--secret exampleapp--handmade".split()
)
_STEMS = dict.fromkeys(_OWN, True) | dict.fromkeys(
    "helper x nb otherapp--x otherapp--nb exampleapp--x exampleapp--otherapp--x "
    "exampleapp--exampleapp--helper EXAMPLEAPP--helper exampleapp--Helper exampleapp--helper.json "
    "exampleapp/helper ownerbot exampleapp--ownerbot topsecret exampleap--helper "
    "exampleapp-helper --helper".split(),
    False,
)


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("agent", _STEMS)
async def test_an_app_names_a_file_under_its_own_prefix_by_its_stem_and_no_other(
    tmp_path, installed_apps, allows, denials, handler, match_info, body, method, agent
):
    """Another app's file and the owner's files outside the app's prefix stay refused."""
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": agent})
    resp, own = await handler(req), _STEMS[agent]
    assert (resp.status, _body(resp).get("code")) == (
        (200, None) if own else (403, "not_own_agent")
    )
    call = getattr(runner, method).await_args
    assert (call and call.kwargs["agent"]) == (agent if own else None)
    assert (allows.call_count, denials.call_count) == ((1, 0) if own else (0, 1))


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("case", ["owner-file-declares-the-stem", "resolver-fails"])
async def test_a_stem_the_resolver_does_not_pick_is_refused(
    tmp_path, installed_apps, denials, handler, match_info, body, method, case, monkeypatch
):
    """The resolver must pick the file of that stem; a fault is a no."""
    if case == "owner-file-declares-the-stem":  # a declared name wins over a stem
        spec = json.dumps({"name": "exampleapp--helper"})
        (installed_apps / "mine.json").write_text(spec, encoding="utf-8")
    else:
        fault = MagicMock(side_effect=OSError())
        monkeypatch.setattr("kiro_crew.agent.session_agent_spec_path", fault)
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": "exampleapp--helper"})
    resp = await handler(req)
    assert (resp.status, _body(resp)["code"]) == (403, "not_own_agent")
    assert getattr(runner, method).await_args is None and denials.call_count == 1


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("gone", ["install-record", "manifest", "app-folder"])
async def test_a_filed_stem_runs_whatever_the_state_of_the_apps_install(
    tmp_path, installed_apps, allows, handler, match_info, body, method, gone
):
    """The proof reads no install record and no manifest: a damaged install refuses nothing."""
    import shutil

    from kiro_crew.apps import manager

    root = manager.app_dir("exampleapp")
    if gone == "app-folder":
        shutil.rmtree(root)
    else:
        (
            root / (manager.INSTALLED_META_FILENAME if gone == "install-record" else "app.json")
        ).unlink()
    for sent in ("exampleapp--helper", "exampleapp--exampleapp--foo", "named"):
        req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": sent})
        assert (await handler(req)).status == 200
        assert getattr(runner, method).await_args.kwargs["agent"] == sent


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("row", ["second-hard-link", "empty-copy", "markdown"])
async def test_the_named_limits_stay_refused(
    tmp_path, installed_apps, denials, handler, match_info, body, method, row
):
    """Pinned so none flips unseen: the resolver reads no spec with two links or no JSON
    object, and both rules pass a ``.json`` file only. Main starts the run in each row."""
    import os

    names = ("mdx", "exampleapp--mdx") if row == "markdown" else ("named", "exampleapp--named")
    if row == "second-hard-link":  # the app's own filed copy, linked a second time
        os.link(installed_apps / "exampleapp--named.json", tmp_path / "second-link")
    elif row == "empty-copy":  # one state in which the resolver cannot read the copy
        (installed_apps / "exampleapp--named.json").write_text("", encoding="utf-8")
    else:  # the owner's markdown spec under the app's prefix
        text = "---\nname: mdx\n---\nbody\n"
        (installed_apps / "exampleapp--mdx.md").write_text(text, encoding="utf-8")
    for sent in names:
        req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": sent})
        resp = await handler(req)
        assert (resp.status, _body(resp)["code"]) == (403, "not_own_agent")
        assert getattr(runner, method).await_args is None
    assert denials.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", ["exampleapp", "", *_CREW_API_CLAIMS], ids=repr)
async def test_task_run_is_refused_under_an_installed_apps_claim_and_no_other(
    tmp_path, app_agents, denials, claim
):
    """``task_run`` posts no agent, so its call under an installed app's claim starts nothing."""
    req, runner = _app_route_request(tmp_path, {}, dict(_TASK_RUN_BODY), app=claim)
    if claim:
        req["internal_auth"] = True  # the claim the middleware derived from the calling session
    resp = await api_taskrunner_start(req)
    if claim == "exampleapp":
        _no_agent_refused(resp, denials, "taskrunner.start")
        runner.start_background.assert_not_awaited()
    else:
        assert resp.status == 200
        assert runner.start_background.await_args.kwargs["agent"] == ""
        denials.assert_not_called()


@pytest.mark.asyncio
@_agent_routes
async def test_an_audit_sink_that_raises_still_refuses_an_app_that_names_no_agent(
    tmp_path, app_agents, denials, handler, match_info, body, method
):
    denials.side_effect = RuntimeError("sink down")
    req, runner = _app_route_request(tmp_path, match_info, body)
    runner._runs["p1"] = TaskRun("s.md", "s", task_id="p1", status="planned")
    resp = await handler(req)
    assert (resp.status, _body(resp)["code"]) == (403, "app_agent_required")
    getattr(runner, method).assert_not_awaited()


@pytest.mark.asyncio
@_agent_routes
@pytest.mark.parametrize("agent,status", [("otherapp--x", 403), (_OWN_AGENT, 200)])
async def test_an_audit_sink_that_raises_changes_no_answer(
    tmp_path, app_agents, denials, allows, handler, match_info, body, method, agent, status
):
    denials.side_effect = allows.side_effect = RuntimeError("sink down")
    req, runner = _app_route_request(tmp_path, match_info, {**body, "agent": agent})
    resp = await handler(req)
    assert resp.status == status
    assert getattr(runner, method).await_count == (status == 200)


@pytest.mark.asyncio
@_agent_routes
async def test_the_app_agent_proof_runs_off_the_event_loop(
    tmp_path, monkeypatch, handler, match_info, body, method
):
    """The proof reads the agents directory, which must not happen on the gateway loop."""
    from kiro_crew.apps import agent_turn_sdk

    threads: list[int] = []
    proof = MagicMock(side_effect=lambda *_: threads.append(threading.get_ident()))
    monkeypatch.setattr(agent_turn_sdk, "_not_own_denial", proof)
    req, _runner_mock = _app_route_request(tmp_path, match_info, {**body, "agent": _OWN_AGENT})
    resp = await handler(req)
    assert resp.status == 200
    assert threads and threading.get_ident() not in threads
