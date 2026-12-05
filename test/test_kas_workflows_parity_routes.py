"""The ``/api/workflows/kas`` parity routes, through the real route table.

Owner and engine checks are the existing ``_refusal`` (stubbed here; it is
pinned by the routes that already use it). Each test drives the route the
dashboard calls and reads the KAS verb the fake process received.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _slot, _state
from kas_workflow_helpers import (
    LOOP_PLAN,
    driven,
    failed_state,
    loop_state,
    make_router,
    parallel_state,
    question_request,
)

import kiro_crew.dashboard.handlers.kas_workflows as kas_handlers
from kiro_crew.dashboard import server
from kiro_crew.dashboard.chat_utils import _dequeue_next_message
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.asyncio


@pytest.fixture
def kas(monkeypatch):
    router = make_router(audit=lambda **_k: None)
    refusals: list[str] = []

    async def no_refusal(_request, operation):
        refusals.append(operation)
        return None

    audits: list[tuple[str, str]] = []
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_handlers, "_refusal", no_refusal)
    monkeypatch.setattr(
        kas_handlers, "_audit_authorization", lambda _r, op, outcome: audits.append((op, outcome))
    )
    return SimpleNamespace(router=router, refusals=refusals, audits=audits)


def _app() -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(get_slot=lambda _k: None)
    server._register_mcp_routes(app)
    return app


async def test_the_read_routes_decide_nothing_and_send_no_turn(kas, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.kas_workflows.project_root.recent_project_dirs", lambda: [str(tmp_path)]
    )
    kas.router.recheck_pending = AsyncMock(side_effect=AssertionError("decided on a read"))

    def no_reconnect():
        raise AssertionError("a read sent a reconnect")

    kas.router.due_reconnects = no_reconnect
    async with TestClient(TestServer(_app())) as client:
        state = await client.get("/api/workflows/kas/state")
        assert state.status == 200, await state.text()
        runs = await client.get("/api/workflows/kas/runs", params={"cwd": str(tmp_path)})
        assert runs.status == 200, await runs.text()
    kas.router.recheck_pending.assert_not_awaited()


async def test_grant_route_calls_resume_with_extend_repeat(kas):
    rt = driven(kas.router, loop_state(), LOOP_PLAN)
    async with TestClient(TestServer(_app())) as client:
        bad = await client.post(
            "/api/workflows/kas/runs/w1/steps/loop/grant", json={"iterations": 0}
        )
        assert bad.status == 400
        resp = await client.post(
            "/api/workflows/kas/runs/w1/steps/loop/grant", json={"iterations": 3}
        )
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    assert body["workflowId"] == "w1" and body["row"]["workflowId"] == "w1"
    assert rt.calls[-1][0] == wire.METHOD_RESUME
    assert rt.calls[-1][1]["extendRepeat"] == {"nodeId": "loop", "additionalIterations": 3}
    assert ("workflow.kas.grant", "allowed:3") in kas.audits
    assert "workflow.kas.grant" in kas.refusals


async def test_complete_route_maps_a_kas_refusal_to_409(kas):
    rt = driven(kas.router, loop_state(), LOOP_PLAN)
    rt.answers[wire.METHOD_UPDATE] = {"updated": False, "message": "only completed"}
    async with TestClient(TestServer(_app())) as client:
        assert (
            await client.post(
                "/api/workflows/kas/runs/w1/steps/loop/complete", json={"status": "x"}
            )
        ).status == 400
        resp = await client.post(
            "/api/workflows/kas/runs/w1/steps/loop/complete", json={"status": "failed"}
        )
        assert resp.status == 409
        assert "only completed" in (await resp.json())["error"]
        rt.answers[wire.METHOD_UPDATE] = {"updated": True, "message": "done"}
        ok = await client.post(
            "/api/workflows/kas/runs/w1/steps/loop/complete",
            json={"status": "completed", "reason": "enough", "path": "loop"},
        )
        assert ok.status == 200
        assert (await ok.json())["message"] == "done"
    assert rt.calls[-1][1]["statusReason"] == "enough"


async def test_retry_and_restart_routes_are_not_taken_by_the_action_route(kas):
    rt = driven(kas.router, failed_state())
    rt.answers[wire.METHOD_RETRY] = {"retriedNodeIds": ["code"]}
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post("/api/workflows/kas/runs/w1/retry", json={})
        assert resp.status == 200, await resp.text()
        assert (await resp.json())["retriedNodeIds"] == ["code"]
        bad = await client.post("/api/workflows/kas/runs/w1/retry", json={"nodeId": 3})
        assert bad.status == 400
        again = await client.post("/api/workflows/kas/runs/w1/restart", json={})
        assert again.status == 200, await again.text()
    assert [m for m, _ in rt.calls][-2:] == [wire.METHOD_RETRY, wire.METHOD_INVOKE]


async def test_step_cancel_route_sends_session_cancel(kas):
    rt = driven(kas.router, parallel_state())
    async with TestClient(TestServer(_app())) as client:
        missing = await client.post("/api/workflows/kas/runs/w1/steps/nope/cancel", json={})
        assert missing.status == 404
        resp = await client.post("/api/workflows/kas/runs/w1/steps/b/cancel", json={"path": "b"})
        assert resp.status == 200, await resp.text()
    assert rt.notifications == [(wire.METHOD_SESSION_CANCEL, {"sessionId": "sb"})]


async def test_questions_are_in_state_and_answered_by_key(kas):
    rt = driven(kas.router, parallel_state())
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(
        5, "sa", "session/request_permission", question_request()
    )
    await async_wait_until(lambda: kas.router.questions(), timeout=FALLBACK_TIMEOUT_SECS)
    async with TestClient(TestServer(_app())) as client:
        state = await (await client.get("/api/workflows/kas/state")).json()
        (held,) = state["questions"]
        assert state["approvals"] == []
        key = held["key"]
        assert (
            await client.post(f"/api/workflows/kas/questions/{key}", json={"answers": {}})
        ).status == 400
        wrong = await client.post(
            f"/api/workflows/kas/questions/{key}", json={"answers": {"tc-9": "Oracle"}}
        )
        assert wrong.status == 409
        resp = await client.post(
            f"/api/workflows/kas/questions/{key}", json={"answers": {"tc-9": "Postgres"}}
        )
        assert resp.status == 200
        assert await resp.json() == {"answered": True, "dismissed": False}
    assert rt.responses == [(5, {"outcome": {"outcome": "selected", "optionId": "pg"}})]


async def test_a_question_can_be_dismissed(kas):
    rt = driven(kas.router, parallel_state())
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(
        6, "sa", "session/request_permission", question_request()
    )
    await async_wait_until(lambda: kas.router.questions(), timeout=FALLBACK_TIMEOUT_SECS)
    key = kas.router.questions()[0]["key"]
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post(f"/api/workflows/kas/questions/{key}", json={"dismiss": True})
        assert await resp.json() == {"answered": False, "dismissed": True}
    assert rt.responses == [(6, {"outcome": {"outcome": "cancelled"}})]


def test_launch_options_are_shape_checked():
    assert kas_handlers._launch_options({"model": "claude-opus-4", "effort": "high"}) == {
        "model": "claude-opus-4",
        "effort": "high",
    }
    assert kas_handlers._launch_options({"model": "auto", "effort": ""}) == {}
    for bad in ({"model": "a b"}, {"effort": 3}):
        assert isinstance(kas_handlers._launch_options(bad), web.Response)


def test_a_launch_option_ending_in_a_newline_is_refused():
    # Given: a model id and an effort level that each end in a newline
    for bad in ({"model": "some-model\n"}, {"effort": "high\n"}):
        # When / Then: the body is refused instead of reaching the launch with the newline
        assert isinstance(kas_handlers._launch_options(bad), web.Response)


async def test_run_start_passes_model_and_effort_to_the_launch(kas, tmp_path, monkeypatch):
    slot = SimpleNamespace(key="chat-1", project=str(tmp_path))
    started: list[str] = []
    slot.enqueue_or_run_prompt = lambda message, *_a, **_k: started.append(message) or True
    app = web.Application()
    app["state"] = SimpleNamespace(
        get_slot=lambda k: slot if k == "chat-1" else None, push_slots_update=lambda: None
    )
    server._register_mcp_routes(app)
    async with TestClient(TestServer(app)) as client:
        bad = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "model": "a b"},
        )
        assert bad.status == 400
        resp = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "model": "m-1", "effort": "low"},
        )
        assert resp.status == 202, await resp.text()
    (launch,) = kas.router._launches.values()
    assert (launch.model, launch.effort) == ("m-1", "low")
    assert started and "launch" in started[0]


async def test_run_start_fits_the_display_name_to_kas_run_label_rules(kas, tmp_path):
    # KAS rejects a runLabel over 100 characters or holding a double quote or a
    # control character, and the launch only reaches KAS after this route
    # answered 202, so the route rewrites the name to fit instead.
    slot = SimpleNamespace(key="chat-1", project=str(tmp_path))
    slot.enqueue_or_run_prompt = lambda *_a, **_k: True
    app = web.Application()
    app["state"] = SimpleNamespace(
        get_slot=lambda k: slot if k == "chat-1" else None, push_slots_update=lambda: None
    )
    server._register_mcp_routes(app)
    long_name = ' Nightly "fix"\nrun ' + "x" * 200
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "runLabel": long_name},
        )
        assert resp.status == 202, await resp.text()
        blank = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "runLabel": " \n\t "},
        )
        assert blank.status == 202, await blank.text()
    first, second = kas.router._launches.values()
    assert first.run_label is not None
    assert first.run_label.startswith("Nightly 'fix' run xxx")
    assert len(first.run_label) <= 100
    assert '"' not in first.run_label and "\n" not in first.run_label
    assert second.run_label is None


class _ColdChat(SimpleNamespace):
    """A chat restored at gateway start: its transcript window is not read yet."""

    def __init__(self, project: str) -> None:
        super().__init__(key="chat-1", project=project, window_pending=True, events=[])
        loop_thread = threading.get_ident()
        chat = self

        class _Window:
            def read(self, _slot):
                where = "off the loop" if threading.get_ident() != loop_thread else "on the loop"
                chat.events.append(f"read {where}")
                return ()

        self._lazy_window = _Window()

    def load_window(self, *_prefetched) -> None:
        self.window_pending = False
        self.events.append("loaded")

    def enqueue_or_run_prompt(self, message, *_args, **_kwargs) -> bool:
        self.events.append("queued with the window pending" if self.window_pending else "queued")
        return True


def _app_with(chats: dict) -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(get_slot=chats.get, push_slots_update=lambda: None)
    server._register_mcp_routes(app)
    return app


async def test_a_launch_reads_a_cold_chats_window_off_the_loop_before_it_queues(kas, tmp_path):
    # Given: a chat restored at gateway start, its window not read yet
    chat = _ColdChat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 202, await resp.text()

    # Then: the window was read on a worker thread and loaded before the launch was queued
    assert chat.events == ["read off the loop", "loaded", "queued"]


async def test_a_launch_into_a_chat_closed_while_its_window_is_read_is_refused(kas, tmp_path):
    # Given: a cold chat that is closed while its window is read
    chat = _ColdChat(str(tmp_path))
    chats = {"chat-1": chat}
    read = chat._lazy_window.read

    def read_while_closed(slot):
        chats.pop("chat-1")
        return read(slot)

    chat._lazy_window.read = read_while_closed

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with(chats))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the launch is refused as naming no open chat, and nothing is queued or registered
    assert resp.status == 400 and body["code"] == "invalid_slot"
    assert "queued" not in chat.events and not kas.router._launches


async def test_workflow_turns_queued_behind_a_busy_turn_never_merge(kas, tmp_path, monkeypatch):
    # Given: a busy chat, with queued messages set to merge into one turn
    state, slot = _state(tmp_path), _slot("chat-1")
    slot.project = str(tmp_path)
    slot._turn_admission_reserved = True
    monkeypatch.setattr(state, "get_slot", lambda key: slot if key == "chat-1" else None)
    monkeypatch.setattr(state, "push_slots_update", lambda: None)

    async def no_turn(*_args, **_kwargs):
        return None

    # When: two runs are launched and a reconnect is sent before the turn ends,
    # with a message of the person's between them
    app = web.Application()
    app["state"] = state
    server._register_mcp_routes(app)
    async with TestClient(TestServer(app)) as client:
        for _ in range(2):
            resp = await client.post(
                "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
            )
            assert resp.status == 202 and (await resp.json())["queued"] is True
    assert slot.enqueue_or_run_prompt("also check the docs", no_turn, state) is False
    assert await kas_handlers._send_reconnect(state, kas.router, "chat-1") is True
    turns = []
    while slot._queue:
        text, consumed = _dequeue_next_message(slot, merge_enabled=True)
        turns.append((len(consumed), router_mod.KasWorkflowRouter.is_turn_action(text)))

    # Then: each launch and the reconnect is a turn of its own that the chat answers
    assert turns == [(1, True), (1, True), (1, False), (1, True)]


async def test_a_driverless_finished_run_offers_only_delete(kas):
    kas.router.mirror.apply_load({"workflowId": "w1", "state": failed_state()})
    async with TestClient(TestServer(_app())) as client:
        row = await (await client.get("/api/workflows/kas/runs/w1")).json()
    assert row["actions"] == ["delete"]
    assert row["questions"] == []


def _model_options(model: str) -> list[dict]:
    """A step session's ``configOptions`` as Kiro Agent sends them: auto, and Opus with levels."""
    options = [
        {
            "type": "select",
            "id": "model",
            "currentValue": model,
            "options": [
                {"value": "auto", "name": "Auto"},
                {
                    "value": "claude-opus-5.5",
                    "name": "Claude Opus 5.5",
                    "description": "Claude Opus 5.5 model",
                    "_meta": {
                        "kiro": {"effortLevels": ["low", "high"], "defaultEffortLevel": "high"}
                    },
                },
            ],
        }
    ]
    if model == "claude-opus-5.5":
        options.append(
            {
                "type": "select",
                "id": "effortLevel",
                "currentValue": "high",
                "options": [{"value": "low"}, {"value": "high"}],
            }
        )
    return options


def _step_on_auto(kas) -> object:
    """Run ``w1``'s step ``b`` running on auto, its session's options reported."""
    rt = driven(kas.router, parallel_state())
    kas.router._step_transcripts.open("sb", ("w1", "b"), complete=True)
    kas.router._step_transcripts.note_models("sb", _model_options("auto"))
    rt.answers[wire.METHOD_SESSION_SET_CONFIG_OPTION] = lambda p: {
        "configOptions": _model_options(p["value"])
    }
    return rt


async def test_model_route_sets_a_steps_model_on_its_runs_process(kas):
    # Given: a running step on auto
    rt = _step_on_auto(kas)

    # When: the dashboard posts a new model for it
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post(
            "/api/workflows/kas/runs/w1/steps/b/model",
            json={"model": "claude-opus-5.5", "path": "b"},
        )
        assert resp.status == 200, await resp.text()
        answer = await resp.json()
        shown = await (await client.get("/api/workflows/kas/runs/w1/steps/b/transcript")).json()

    # Then: Kiro Agent got the set on the step's session, and the step chat names it
    assert rt.calls[-1] == (
        wire.METHOD_SESSION_SET_CONFIG_OPTION,
        {"sessionId": "sb", "configId": "model", "value": "claude-opus-5.5"},
    )
    assert answer == {"model": "claude-opus-5.5", "effort": "high"}
    assert (shown["model"], shown["effort"], shown["defaultEffort"]) == (
        "claude-opus-5.5",
        "high",
        "high",
    )
    assert [o["id"] for o in shown["modelOptions"]] == ["auto", "claude-opus-5.5"]
    assert shown["effortOptions"] == ["low", "high"]
    assert ("workflow.kas.step_model", "allowed") in kas.audits
    assert "workflow.kas.step_model" in kas.refusals


@pytest.mark.parametrize(
    "body",
    [{}, {"model": 3}, {"model": "  "}, {"effort": 5}, {"model": "m" * 201}, {"effort": "e" * 201}],
)
async def test_model_route_refuses_a_malformed_body_unsent(kas, body):
    rt = _step_on_auto(kas)
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post("/api/workflows/kas/runs/w1/steps/b/model", json=body)
        assert resp.status == 400 and (await resp.json())["code"] == "invalid_model"
    assert not any(m == wire.METHOD_SESSION_SET_CONFIG_OPTION for m, _ in rt.calls)


async def test_model_route_maps_an_unknown_step_and_a_refusal(kas):
    rt = _step_on_auto(kas)
    async with TestClient(TestServer(_app())) as client:
        missing = await client.post(
            "/api/workflows/kas/runs/w1/steps/nope/model", json={"model": "auto"}
        )
        refused = await client.post(
            "/api/workflows/kas/runs/w1/steps/b/model", json={"model": "gpt-9"}
        )
        assert missing.status == 404 and (await missing.json())["code"] == "step_unknown"
        assert refused.status == 409
        assert "does not offer that model" in (await refused.json())["error"]
    assert not any(m == wire.METHOD_SESSION_SET_CONFIG_OPTION for m, _ in rt.calls)
