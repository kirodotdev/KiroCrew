"""The workflow launch routes ask a person before a start the model asked for.

Each route that starts a run (a script, a request, a saved workflow, a rerun) holds a
start that arrives with the internal secret on the manager's spawn approval callback
before it admits or starts the run, under the ``interactive`` and ``reads`` approval
modes; the owner's own start goes straight to admission. These tests drive the routes
themselves, so they read only names the routes module and ``spawn_preview`` already had.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.workflows as wf
from kiro_crew.dashboard.handlers import workflow_start_ask
from kiro_crew.messaging import owner_grants
from kiro_crew.subagent_manager.admission import spawn_preview
from kiro_crew.subagent_manager.admission.spawn_preview import TASK_HIDDEN
from kiro_crew.testing.wait import async_wait_until, finished

SESSION = "dashboard:chat-1"
SOURCE = 'META = {"name": "probe"}\nasync def workflow(ctx):\n    return "done"\n'


def _manager(*, policy: str = "", yolo: bool = False, auto_spawn: bool = False, answer=True):
    """A manager double with the fields the rungs and the prompt read."""
    sessions = MagicMock()
    sessions.get_approval_policy.return_value = policy
    asked: list[tuple[str, str, str]] = []

    async def on_spawn_approval(request_id: str, description: str, parent: str):
        asked.append((request_id, description, parent))
        if isinstance(answer, BaseException):
            raise answer
        if answer == "never":
            await asyncio.Event().wait()
        return answer

    return SimpleNamespace(
        _sessions=sessions,
        _agents={},
        _is_yolo=lambda: yolo,
        _ctx_builder=SimpleNamespace(hooks=SimpleNamespace(auto_approve_subagent_spawn=auto_spawn)),
        _on_spawn_approval=on_spawn_approval,
        asked=asked,
    )


def _state(mode: str = "interactive", manager=None, **extra):
    return SimpleNamespace(
        gateway_approval_mode=mode, subagents=manager, is_yolo_active=lambda: False, **extra
    )


def _service(source: str = "run()", **extra):
    """A workflow service whose saved workflow and past run hold *source*."""
    return SimpleNamespace(
        get_definition=lambda _ref: {"source": source},
        registry=SimpleNamespace(get=lambda _run_id: SimpleNamespace(source=source)),
        **extra,
    )


# --- the launch routes ----------------------------------------------------------


@web.middleware
async def _internal(request, handler):
    request["internal_auth"] = True
    return await handler(request)


@web.middleware
async def _owner(request, handler):
    request["app"] = ""
    return await handler(request)


def _app(state, middleware=_internal):
    app = web.Application(middlewares=[middleware])
    app["state"] = state
    app.router.add_post("/api/workflows/run", wf.api_workflow_run)
    app.router.add_post("/api/workflows/run_intent", wf.api_workflow_run_intent)
    app.router.add_post(
        "/api/workflows/definitions/{workflow_ref}/run", wf.api_workflow_definition_run
    )
    app.router.add_post("/api/workflows/runs/{run_id}/rerun", wf.api_workflow_run_rerun)
    return app


def _rejected_admission():
    return SimpleNamespace(
        rejected=True,
        refusal_response=lambda: web.json_response({"code": "admitted_then_held"}, status=429),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_the_run_route_asks_before_admission(approved):
    manager = _manager(answer=approved)
    state = _state(manager=manager, workflow_service=_service(start=AsyncMock()))
    admit = AsyncMock(return_value=_rejected_admission())
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_admit_workflow_run", admit),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(
                "/api/workflows/run", json={"source": SOURCE}, headers={"X-Session-Key": SESSION}
            )
    assert len(manager.asked) == 1
    assert response.status == (429 if approved else 403)
    assert admit.await_count == (1 if approved else 0)
    state.workflow_service.start.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/workflows/run", {"source": SOURCE}),
        ("/api/workflows/run_intent", {"intent": "tidy the notes"}),
        ("/api/workflows/definitions/weekly-digest/run", {"input": "this week"}),
        ("/api/workflows/runs/wf_3/rerun", {"from_index": 2}),
    ],
)
@pytest.mark.parametrize("withheld", [False, True])
async def test_a_non_owners_turn_climbs_none_of_the_owners_rungs(path, body, withheld):
    """YOLO, a trusted chat and the spawn hook start the owner's turn's workflow unasked,
    and not one another sender's channel turn asked for, as its spawn (``owner_grants``)."""
    manager = _manager(policy="auto", yolo=True, auto_spawn=True, answer=False)
    ask, marks = manager._on_spawn_approval, []

    async def _ask_noting_the_mark(*args):
        marks.append(owner_grants.asking_run_withheld())  # the approver's YOLO and Trust read it
        return await ask(*args)

    manager._on_spawn_approval = _ask_noting_the_mark
    state = _state(manager=manager, workflow_service=_service(start=AsyncMock()))
    admit = AsyncMock(return_value=_rejected_admission())
    started = AsyncMock(return_value={"run_id": "wf_9"})
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_admit_workflow_run", admit),
        patch.object(wf, "_start_admitted", started),
        owner_grants.withheld_turn(SESSION, honored=not withheld),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
    assert marks == ([True] if withheld else [])
    assert len(manager.asked) == (1 if withheld else 0)
    launched = 429 if path == "/api/workflows/run" else 200  # the run route's admission is held
    assert response.status == (403 if withheld else launched)
    assert admit.await_count + started.await_count == (0 if withheld else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/workflows/run", {"source": SOURCE}),
        ("/api/workflows/run_intent", {"intent": "tidy the notes"}),
        ("/api/workflows/definitions/weekly-digest/run", {"input": "this week"}),
        ("/api/workflows/runs/wf_3/rerun", {"from_index": 2}),
    ],
)
async def test_a_withdraw_after_a_restart_into_auto_reaches_no_launch(path, body):
    manager = _manager(answer=True)
    state = _state("auto", manager=manager, workflow_service=_service(start=AsyncMock()))
    admit = AsyncMock(return_value=_rejected_admission())
    started = AsyncMock(return_value={"run_id": "wf_9"})
    withdraw = {**body, "approval": "workflow:0123456789abcdef", "withdraw": True}
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_admit_workflow_run", admit),
        patch.object(wf, "_start_admitted", started),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=withdraw, headers={"X-Session-Key": SESSION})
    assert response.status == 403
    assert manager.asked == []
    admit.assert_not_awaited()
    started.assert_not_awaited()
    state.workflow_service.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_owners_run_route_does_not_ask():
    manager = _manager(answer=False)
    state = _state(manager=manager, workflow_service=_service(start=AsyncMock()))
    admit = AsyncMock(return_value=_rejected_admission())
    with (
        patch(
            "kiro_crew.dashboard.handlers._shared.require_owner_dashboard_request",
            AsyncMock(return_value=None),
        ),
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_admit_workflow_run", admit),
    ):
        async with TestClient(TestServer(_app(state, _owner))) as client:
            response = await client.post("/api/workflows/run", json={"source": SOURCE})
    assert response.status == 429
    assert manager.asked == []
    admit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "shown"),
    [
        ("/api/workflows/run_intent", {"intent": "tidy the notes"}, "workflow_run(tidy the notes)"),
        (
            "/api/workflows/definitions/weekly-digest/run",
            {"input": "this week"},
            "workflow_run(/workflow weekly-digest this week\n\nrun())",
        ),
        (
            "/api/workflows/runs/wf_3/rerun",
            {"from_index": 2},
            "workflow_rerun_subtree(wf_3 from call 2\n\nrun())",
        ),
    ],
)
@pytest.mark.parametrize("approved", [True, False])
async def test_the_other_launch_routes_ask_before_they_start(path, body, shown, approved):
    manager = _manager(answer=approved)
    state = _state(manager=manager, workflow_service=_service())
    started = AsyncMock(return_value={"run_id": "wf_9"})
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_start_admitted", started),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
    assert [description for _, description, _ in manager.asked] == [shown]
    assert response.status == (200 if approved else 403)
    assert started.await_count == (1 if approved else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "shown"),
    [
        (
            "/api/workflows/definitions/weekly-digest/run",
            {"args": {"input": "mail the board"}},
            'workflow_run(/workflow weekly-digest args={"input": "mail the board"}\n\nrun())',
        ),
        (
            "/api/workflows/run",
            {"source": "run()", "args": {"to": "board", "dry": False}},
            'workflow_run(run() args={"dry": false, "to": "board"})',
        ),
        (
            "/api/workflows/run_intent",
            {"intent": "tidy the notes", "args": {"folder": "notes"}},
            'workflow_run(tidy the notes args={"folder": "notes"})',
        ),
    ],
)
async def test_the_prompt_shows_the_args_the_run_is_handed(path, body, shown):
    manager = _manager(answer=False)
    state = _state(manager=manager, workflow_service=_service())
    with patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
    assert [description for _, description, _ in manager.asked] == [shown]
    assert response.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body", "shown"),
    [
        ("/api/workflows/run", {"source": "a = 1\r\nb = 2\r\n"}, "workflow_run(a = 1\nb = 2\n)"),
        (
            "/api/workflows/run_intent",
            {"intent": "tidy\r\nthe notes"},
            "workflow_run(tidy\nthe notes)",
        ),
        (
            "/api/workflows/definitions/weekly-digest/run",
            {"input": "this\r\nweek"},
            "workflow_run(/workflow weekly-digest this\nweek\n\nrun())",
        ),
        (
            "/api/workflows/runs/wf_3/rerun",
            {"from_index": 2, "source": "a = 1\r\nb = 2"},
            "workflow_rerun_subtree(wf_3 from call 2: a = 1\nb = 2)",
        ),
        ("/api/workflows/run", {"source": "a = 1\rb = 2\r\n"}, f"workflow_run({TASK_HIDDEN})"),
    ],
)
async def test_a_crlf_line_break_shows_as_a_line_break(path, body, shown):
    manager = _manager(answer=False)
    state = _state(manager=manager, workflow_service=_service())
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
    assert [description for _, description, _ in manager.asked] == [shown]
    assert response.status == 403


@pytest.mark.asyncio
async def test_the_card_can_open_the_whole_of_what_is_started():
    """The prompt's one line holds 80 characters; the dashboard card opens the rest."""
    manager = _manager(answer=False)
    ask, opened = manager._on_spawn_approval, []

    async def on_spawn_approval(*args):
        opened.append(spawn_preview.whole_text())
        return await ask(*args)

    manager._on_spawn_approval = on_spawn_approval
    intent = f"tidy the notes {'and the lists ' * 20}then delete LAST_PART"
    state = _state(manager=manager, workflow_service=_service(start=AsyncMock()))
    with patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)):
        async with TestClient(TestServer(_app(state))) as client:
            await client.post(
                "/api/workflows/run_intent",
                json={"intent": intent},
                headers={"X-Session-Key": SESSION},
            )
    [(_id, line, _parent)] = manager.asked
    assert "LAST_PART" not in line
    [text] = opened
    assert "LAST_PART" in text


@pytest.mark.asyncio
async def test_a_parked_start_keeps_a_bounded_text(monkeypatch: pytest.MonkeyPatch):
    """The start can wait for hours, and its source and arguments have no bound of their own."""
    kept: list[str] = []

    async def decide(*args):
        kept.extend(arg for arg in args if isinstance(arg, str))
        return "workflow_start_not_approved"

    monkeypatch.setattr(workflow_start_ask, "_decide", decide)
    state = _state(manager=_manager(answer=False), workflow_service=_service(start=AsyncMock()))
    with patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)):
        async with TestClient(TestServer(_app(state))) as client:
            await client.post(
                "/api/workflows/run_intent",
                json={"intent": "tidy " * 20_000},
                headers={"X-Session-Key": SESSION},
            )
    assert kept and max(map(len, kept)) < spawn_preview.WHOLE_TEXT_CHARS + 100


_SAVED_STARTS = [
    ("/api/workflows/definitions/weekly-digest/run", {"input": "this week"}),
    ("/api/workflows/runs/wf_3/rerun", {"from_index": 2}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "body"), _SAVED_STARTS)
async def test_the_card_opens_the_script_a_saved_start_only_names(path, body):
    opened = []

    async def on_spawn_approval(*_args):
        opened.append(spawn_preview.whole_text())
        return False

    manager = _manager()
    manager._on_spawn_approval = on_spawn_approval
    state = _state("auto", manager=manager, workflow_service=_service(SOURCE))
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
    assert response.status == 403
    [text] = opened
    assert text.endswith(SOURCE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("script", "shown"), [("run_it()", "run_it()"), ("run_it()\u202e", TASK_HIDDEN)]
)
async def test_a_short_or_hidden_saved_script_shows_on_the_prompts_line(script, shown):
    manager = _manager(answer=False)
    state = _state("auto", manager=manager, workflow_service=_service(script))
    with patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)):
        async with TestClient(TestServer(_app(state))) as client:
            await client.post(
                "/api/workflows/definitions/digest/run", json={}, headers={"X-Session-Key": SESSION}
            )
    [(_id, line, _parent)] = manager.asked
    assert shown in line


@pytest.mark.asyncio
async def test_a_script_that_changes_while_a_collect_waits_is_not_started():
    """The tool's collect is already waiting for the answer when the script changes."""
    answer = asyncio.Event()

    async def on_spawn_approval(*_args):
        await finished(answer.wait(), "the test's answer")
        return True

    manager = _manager()
    manager._on_spawn_approval = on_spawn_approval
    record = {"source": SOURCE}
    service = _service(SOURCE)
    service.get_definition = lambda _ref: dict(record)
    state = _state(manager=manager, workflow_service=service)
    started = AsyncMock(return_value={"run_id": "wf_9"})
    path, body = _SAVED_STARTS[0]
    waiting = asyncio.Event()
    real_wait = asyncio.wait

    async def _wait(tasks, **kwargs):
        if any(parked.decision in tasks for parked in workflow_start_ask._PARKED.values()):
            waiting.set()
        return await real_wait(tasks, **kwargs)

    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_start_admitted", started),
        patch.object(workflow_start_ask.asyncio, "wait", _wait),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            headers = {"X-Session-Key": SESSION}
            pending = await (await client.post(path, json=body, headers=headers)).json()
            collect = asyncio.ensure_future(
                client.post(path, json={**body, "approval": pending["approval"]}, headers=headers)
            )
            try:
                await async_wait_until(
                    lambda: waiting.is_set() or collect.done(), describe=lambda: "no collect"
                )
                record["source"] = "other()"
            finally:
                answer.set()
            response = await finished(collect, "the collect")
    assert response.status == 403
    started.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize(("path", "body"), _SAVED_STARTS)
async def test_a_yes_starts_only_the_saved_script_the_card_showed(path, body, edited):
    answer = asyncio.Event()

    async def on_spawn_approval(*_args):
        await finished(answer.wait(), "the test's answer")
        return True

    manager = _manager()
    manager._on_spawn_approval = on_spawn_approval
    state = _state(manager=manager, workflow_service=_service(SOURCE))
    started = AsyncMock(return_value={"run_id": "wf_9"})
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_start_admitted", started),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            headers = {"X-Session-Key": SESSION}
            pending = await (await client.post(path, json=body, headers=headers)).json()
            if edited:
                state.workflow_service = _service(SOURCE + "# more\n")
            answer.set()
            response = await client.post(
                path, json={**body, "approval": pending["approval"]}, headers=headers
            )
            reply = await response.json()
    assert response.status == (403 if edited else 200)
    assert started.await_count == (0 if edited else 1)
    assert not edited or "changed" in reply["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("source_format", ["python", "task-plan"])
async def test_an_edit_during_admission_starts_nothing(edited, source_format, task_runner_on):
    """The service checks the definition it passes to the executor, with no later lookup."""
    from kiro_crew.workflows.service import WorkflowService

    record = {
        "id": "w1",
        "slug": "digest",
        "revision": 1,
        "source": SOURCE,
        "format": source_format,
    }
    service = WorkflowService(sessions=MagicMock(), persist=False)
    executor = AsyncMock(return_value={"run_id": "wf_9"})
    service.start = executor
    service.attach_task_runner(SimpleNamespace(start_workflow_definition=executor))
    service.get_definition = MagicMock(return_value=record)

    async def admitted(_request, _svc, _body, start):
        service.get_definition = MagicMock(side_effect=[{**record, "revision": 2 if edited else 1}])
        return await start()

    state = _state("auto", manager=_manager(answer=True), workflow_service=service)
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_start_admitted", admitted),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            path, body = _SAVED_STARTS[0]
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
            reply = await response.json()
    assert response.status == (403 if edited else 200), reply
    assert executor.await_count == (0 if edited else 1)
    service.get_definition.assert_called_once_with("weekly-digest")


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "body"), _SAVED_STARTS)
async def test_a_start_with_no_script_to_show_opens_no_card(path, body):
    """A name nobody saved, or a run still being written, could hold any script by the yes."""
    manager = _manager(answer=True)
    state = _state("auto", manager=manager, workflow_service=_service(""))
    started = AsyncMock(return_value={"run_id": "wf_9"})
    with (
        patch.object(wf, "_private_memory_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_start_admitted", started),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(path, json=body, headers={"X-Session-Key": SESSION})
            reply = await response.json()
    assert (response.status, reply["code"]) == (404, "workflow_start_no_script")
    assert manager.asked == []
    started.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_rerun_is_handed_the_script_the_card_showed():
    """A blank edit is no edit, so the card shows the run's own script."""
    rerun = AsyncMock(return_value={"run_id": "wf_9"})
    state = _state(
        "auto",
        manager=_manager(answer=True),
        workflow_service=_service(SOURCE, rerun_subtree=rerun),
    )

    async def admitted(_request, _svc, _body, start):
        return await start()

    with (
        patch.object(wf, "_run_scope_refusal", AsyncMock(return_value=None)),
        patch.object(wf, "_start_admitted", admitted),
    ):
        async with TestClient(TestServer(_app(state))) as client:
            response = await client.post(
                "/api/workflows/runs/wf_3/rerun",
                json={"from_index": 2, "source": "  "},
                headers={"X-Session-Key": SESSION},
            )
    assert response.status == 200
    assert rerun.await_args.kwargs["source"] == SOURCE
