"""The ``/api/workflows/kas`` parity routes, through the real route table.

Owner and engine checks are the existing ``_refusal`` (stubbed here; it is
pinned by the routes that already use it). Each test drives the route the
dashboard calls and reads the KAS verb the fake process received.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _slot, _state
from kas_workflow_helpers import (
    LOOP_PLAN,
    ChatProvider,
    FakeRuntime,
    driven,
    failed_state,
    loop_state,
    make_router,
    name_chat_session,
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


async def test_run_control_route_pauses_a_run_on_the_process_that_drives_it(kas):
    # Given: a running run its chat's Kiro Agent process drives
    rt = driven(kas.router, parallel_state())

    # When: the dashboard pauses it with a reason
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post("/api/workflows/kas/runs/w1/pause", json={"reason": "lunch"})
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    # Then: Kiro Agent got the pause for that run, and the answer carries the run's row
    method, params = rt.calls[-1]
    assert method == wire.METHOD_PAUSE and params["workflowId"] == "w1"
    assert body["workflowId"] == "w1" and body["row"]["workflowId"] == "w1"
    assert ("workflow.kas.pause", "allowed") in kas.audits


async def test_run_control_route_refuses_an_unknown_action_and_an_undriven_run(kas):
    # Given: a run that no live Kiro Agent process drives
    kas.router.mirror.apply_load({"workflowId": "w1", "state": parallel_state()})

    # When: the dashboard asks for an action that does not exist, then pauses the run
    async with TestClient(TestServer(_app())) as client:
        unknown = await client.post("/api/workflows/kas/runs/w1/explode", json={})
        unknown_body = await unknown.json()
        paused = await client.post("/api/workflows/kas/runs/w1/pause")
        paused_body = await paused.json()

    # Then: the unknown action is a 400, and the pause a 409 saying to open the run's chat
    assert unknown.status == 400 and unknown_body["code"] == "invalid_action"
    assert paused.status == 409 and paused_body["code"] == "kas_workflow_error"
    assert "Open the run's chat" in paused_body["error"]
    assert not any(op.startswith("workflow.kas.") for op, _ in kas.audits)


def _park_step_a(kas, rt) -> None:
    """Step ``a`` of run ``w1`` parks for the person's next message, as KAS reports it."""
    kas.router.sink_for(rt).on_notification(
        wire.NOTIFY_NODE_PAUSED,
        {
            "workflowId": "w1",
            "nodeId": "a",
            "reason": "Step requested user input via send_message.",
            "attention": [{"kind": "question", "nodeId": "a", "sessionId": "sa"}],
        },
    )


async def test_step_reply_route_sends_the_reply_as_a_prompt_on_the_steps_session(kas):
    # Given: a run whose step a is parked for the person's next message
    rt = driven(kas.router, parallel_state())
    _park_step_a(kas, rt)

    # When: the dashboard posts the person's reply to that step
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post(
            "/api/workflows/kas/runs/w1/steps/a/reply", json={"text": " Use the v2 schema. "}
        )
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    # Then: the reply reached Kiro Agent as a prompt on step a's own session
    assert body == {"sent": True}
    assert rt.calls[-1] == (
        wire.METHOD_SESSION_PROMPT,
        {"sessionId": "sa", "prompt": [{"type": "text", "text": "Use the v2 schema."}]},
    )
    assert ("workflow.kas.step_reply", "allowed") in kas.audits


async def test_step_reply_route_refuses_a_missing_text_an_unknown_step_and_a_busy_step(kas):
    # Given: a run whose steps are both running, none waiting for a reply
    rt = driven(kas.router, parallel_state())

    # When: the dashboard posts no text, a reply to a step that never started, and a
    # reply to a running step
    async with TestClient(TestServer(_app())) as client:
        no_text = await client.post("/api/workflows/kas/runs/w1/steps/a/reply", json={})
        no_text_body = await no_text.json()
        unknown = await client.post(
            "/api/workflows/kas/runs/w1/steps/nope/reply", json={"text": "hi"}
        )
        unknown_body = await unknown.json()
        busy = await client.post("/api/workflows/kas/runs/w1/steps/a/reply", json={"text": "hi"})
        busy_body = await busy.json()

    # Then: each is refused with its own code, and Kiro Agent got no prompt
    assert no_text.status == 400 and no_text_body["code"] == "invalid_reply"
    assert unknown.status == 404 and unknown_body["code"] == "step_unknown"
    assert busy.status == 409 and "not waiting" in busy_body["error"]
    assert not any(m == wire.METHOD_SESSION_PROMPT for m, _ in rt.calls)


async def test_step_transcript_route_answers_404_for_a_step_that_never_started(kas):
    # Given: a running run with steps a and b
    driven(kas.router, parallel_state())

    # When: the dashboard reads the chat of a step the run does not have
    async with TestClient(TestServer(_app())) as client:
        resp = await client.get("/api/workflows/kas/runs/w1/steps/nope/transcript")
        body = await resp.json()

    # Then: the answer is 404 step_unknown
    assert resp.status == 404 and body["code"] == "step_unknown"


def _permission_request() -> dict:
    return {
        "sessionId": "sa",
        "toolCall": {"title": "Run it", "rawInput": {"command": "npm test"}},
        "options": [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Reject"},
        ],
    }


async def test_approval_route_answers_a_held_step_permission_request(kas):
    # Given: step a of a driven run holds a permission request for the person
    rt = driven(kas.router, parallel_state())
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(
        12, "sa", "session/request_permission", _permission_request()
    )
    await async_wait_until(lambda: kas.router.approvals(), timeout=FALLBACK_TIMEOUT_SECS)
    key = kas.router.approvals()[0]["key"]

    # When: the dashboard posts no option, then the person's Allow
    async with TestClient(TestServer(_app())) as client:
        missing = await client.post(f"/api/workflows/kas/approvals/{key}", json={})
        missing_body = await missing.json()
        resp = await client.post(f"/api/workflows/kas/approvals/{key}", json={"optionId": "yes"})
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    # Then: the empty answer is a 400, and Kiro Agent got the Allow for that request
    assert missing.status == 400 and missing_body["code"] == "invalid_option"
    assert body == {"answered": True}
    assert rt.responses == [(12, {"outcome": {"outcome": "selected", "optionId": "yes"}})]
    assert ("workflow.kas.approve", "answered:yes") in kas.audits


async def test_approval_route_answers_409_for_a_request_no_longer_held(kas):
    # Given: no permission request is held

    # When: the dashboard answers a key the router does not hold
    async with TestClient(TestServer(_app())) as client:
        resp = await client.post("/api/workflows/kas/approvals/gone", json={"optionId": "yes"})
        body = await resp.json()

    # Then: the answer is a 409 and nothing is audited as answered
    assert resp.status == 409 and body["code"] == "kas_workflow_error"
    assert ("workflow.kas.approve", "answered:yes") not in kas.audits


async def test_slot_runs_route_answers_a_chats_runs_with_what_the_router_holds(kas):
    # Given: run w1 belongs to chat-1's Kiro Agent session
    driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")

    # When: the dashboard reads chat-1's runs
    async with TestClient(TestServer(_app())) as client:
        resp = await client.get("/api/workflows/kas/slots/chat-1/runs")
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    # Then: the answer lists w1 with the held approvals, questions and the revision
    assert [run["workflowId"] for run in body["runs"]] == ["w1"]
    assert body["approvals"] == [] and body["questions"] == []
    assert body["revision"] == kas.router.revision
    assert "workflow.kas.slot_runs" in kas.refusals


async def test_slot_runs_route_maps_a_failed_listing_to_409(kas, monkeypatch):
    # Given: Kiro Agent refuses to list a chat's runs
    async def refused(_slot_key):
        raise router_mod.KasWorkflowError("Kiro Agent could not list the runs.")

    monkeypatch.setattr(kas.router, "chat_runs", refused)

    # When: the dashboard reads the chat's runs
    async with TestClient(TestServer(_app())) as client:
        resp = await client.get("/api/workflows/kas/slots/chat-1/runs")
        body = await resp.json()

    # Then: the refusal is a 409 carrying Kiro Agent's reason
    assert resp.status == 409 and body["error"] == "Kiro Agent could not list the runs."


async def test_slot_reconnect_route_sends_an_open_chat_its_reconnect_turn(kas, tmp_path):
    # Given: an idle open chat whose automatic reconnects ran out
    sent: list[str] = []
    slot = SimpleNamespace(key="chat-1", project=str(tmp_path))
    slot.enqueue_or_run_prompt = lambda message, *_a, **_k: sent.append(message) or True
    kas.router._reconnect_tries["chat-1"] = 99

    # When: the dashboard asks to reconnect that chat, and then a chat that is not open
    async with TestClient(TestServer(_app_with({"chat-1": slot}))) as client:
        resp = await client.post("/api/workflows/kas/slots/chat-1/reconnect")
        body = await resp.json()
        closed = await client.post("/api/workflows/kas/slots/gone/reconnect")
        closed_body = await closed.json()

    # Then: the open chat got one reconnect turn and its tries start over; the closed one is a 400
    assert resp.status == 202 and body == {"slot": "chat-1"}
    assert len(sent) == 1 and router_mod.KasWorkflowRouter.reconnect_token(sent[0])
    assert "chat-1" not in kas.router._reconnect_tries
    assert closed.status == 400 and closed_body["code"] == "invalid_slot"
    assert kas.audits.count(("workflow.kas.reconnect", "allowed")) == 1


async def test_slot_reconnect_route_refuses_a_chat_pause_all_holds(kas, tmp_path, monkeypatch):
    from kiro_crew import crew_pause

    # Given: an open chat that Pause all holds, whose automatic reconnects ran out
    slot = SimpleNamespace(key="chat-1", project=str(tmp_path))
    slot.enqueue_or_run_prompt = lambda *_a, **_k: pytest.fail("a paused chat gets no turn")
    kas.router._reconnect_tries["chat-1"] = (3, 0.0)
    monkeypatch.setattr(crew_pause, "holds_slot", lambda held: held is slot)

    # When: the person presses Reconnect on it
    async with TestClient(TestServer(_app_with({"chat-1": slot}))) as client:
        resp = await client.post("/api/workflows/kas/slots/chat-1/reconnect")
        body = await resp.json()

    # Then: main's paused-crew refusal, no turn queued, and the try count untouched
    assert resp.status == 409
    assert body == {
        "error": "This crew is paused. Resume it from the Board.",
        "code": "crew_paused",
    }
    assert kas.router._reconnect_tries["chat-1"] == (3, 0.0)
    assert ("workflow.kas.reconnect", "allowed") not in kas.audits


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


class _Chat(SimpleNamespace):
    """An open chat with a project, which keeps the rows written to it."""

    def __init__(self, project: str, **extra) -> None:
        fields = {"running": False, "_pending_reset_history_key": None, "agent": ""}
        fields.update(extra)
        super().__init__(key="chat-1", project=project, rows=[], memory_mode="", **fields)

    def append(self, role, content, cls="", **_kwargs) -> None:
        self.rows.append((role, content, cls))

    def enqueue_or_run_prompt(self, *_args, **_kwargs) -> bool:
        raise AssertionError("a launch queues no turn")


class _Sessions:
    """The session registry: *provider* is the chat's live session, or there is none.

    ``first_turn`` is that session's first-turn observation (a pre-warm no turn
    claimed holds FRESH or RESUMED), taken as the real manager takes it; the
    context marks a taker leaves for the next turn are kept in ``marks``.
    """

    def __init__(self, provider=None, *, resumable: bool = False, first_turn: str = "") -> None:
        from kiro_crew.session_parts.record import FirstTurnState

        self.provider = provider
        self.resumable = resumable
        self.retiring = False
        self.reads = 0
        self.first_turn = FirstTurnState[first_turn or "NOTHING_ARMED"]
        self.marks: list[str] = []

    def get_provider(self, _key):
        self.reads += 1
        return self.provider

    async def is_provider_alive(self, _key):
        return True if self.provider is not None else None

    def resumable_hint(self, _key) -> bool:
        return self.resumable

    def is_retiring(self, _key) -> bool:
        return self.retiring

    def take_first_turn(self, key, provider):
        from kiro_crew.session_parts import claims

        live = SimpleNamespace(provider=self.provider, first_turn=self.first_turn)
        manager = SimpleNamespace(_sessions={key: live}, _fold_key=lambda k: k)
        taken = claims.take_first_turn(manager, key, provider)
        self.first_turn = live.first_turn
        return taken

    def mark_provider_switch_replay(self, _key) -> bool:
        self.marks.append("replay")
        return True

    def mark_needs_reinjection(self, _key) -> None:
        self.marks.append("reinjection")


def _kas_session(workflow_id: str = "w1") -> tuple[FakeRuntime, _Sessions]:
    """A live Kiro Agent session ``acp-parent`` whose process names a new run *workflow_id*."""
    rt = FakeRuntime()
    rt.answers[wire.METHOD_NEW] = {
        "workflowId": workflow_id,
        "initialState": {"status": "running", "workflowName": "count-notes"},
    }
    return rt, _Sessions(ChatProvider(rt))


def _new_params(rt: FakeRuntime) -> list[dict]:
    """The params of each ``_kiro/workflow/new`` the process received."""
    return [params for method, params in rt.calls if method == wire.METHOD_NEW]


async def test_run_start_passes_model_and_effort_to_the_launch(kas, tmp_path):
    # Given: an open chat on a live Kiro Agent session
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path))

    # When: a launch names a malformed model, then a model and an effort level
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        bad = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "model": "a b"},
        )
        resp = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "model": "m-1", "effort": "low"},
        )
        assert resp.status == 200, await resp.text()

    # Then: the malformed one is a 400, and the run is created on that model and level
    assert bad.status == 400
    (params,) = _new_params(rt)
    assert (params["modelId"], params["effortLevel"]) == ("m-1", "low")


async def test_run_start_fits_the_display_name_to_kas_run_label_rules(kas, tmp_path):
    # Given: an open chat on a live Kiro Agent session. KAS rejects a runLabel
    # over 100 characters or holding a double quote or a control character, so
    # the route rewrites the person's display name to fit instead.
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path))
    long_name = ' Nightly "fix"\nrun ' + "x" * 200

    # When: one launch carries that name and another a blank one
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "runLabel": long_name},
        )
        assert resp.status == 200, await resp.text()
        blank = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "runLabel": " \n\t "},
        )
        assert blank.status == 200, await blank.text()

    # Then: Kiro Agent got the fitted label, and no label for the blank one
    first, second = _new_params(rt)
    assert first["runLabel"].startswith("Nightly 'fix' run xxx")
    assert len(first["runLabel"]) <= 100
    assert '"' not in first["runLabel"] and "\n" not in first["runLabel"]
    assert "runLabel" not in second


@pytest.mark.parametrize(
    "inputs",
    [
        {"task": "x" * (router_mod._MAX_LAUNCH_FIELD_CHARS + 1)},
        {"task": "x" * (16 * 1024 + 1)},
        {"x" * (router_mod._MAX_LAUNCH_FIELD_CHARS + 1): "v"},
        {f"k{i}": "v" for i in range(router_mod.MAX_LAUNCH_INPUTS + 1)},
    ],
    ids=["value-past-the-field-bound", "value-past-16-kib", "long-name", "one-input-too-many"],
)
async def test_a_launch_past_the_input_bounds_gets_the_routers_one_refusal(kas, tmp_path, inputs):
    # Given: an open chat on a live Kiro Agent session, and launch inputs past the router's bounds
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path))

    # When: the launch is posted
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs",
            json={"slot": "chat-1", "source": "bundled://x", "inputs": inputs},
        )
        body = await resp.json()

    # Then: every case gets the router's one refusal, and nothing reached Kiro Agent
    assert (resp.status, body["code"]) == (409, "kas_workflow_error"), body
    assert body["error"] == "The workflow inputs are too many or too long."
    assert rt.calls == [] and chat.rows == []


async def test_a_launch_answers_200_with_the_run_started_on_the_chats_session(kas, tmp_path):
    # Given: an idle open chat on a live Kiro Agent session
    rt, sessions = _kas_session("w7")
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the run was created with the chat's session as parent and started, and
    # the 200 carries its id and its row; the start is audited
    assert resp.status == 200, body
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert _new_params(rt)[0]["parentSessionId"] == "acp-parent"
    assert (body["slot"], body["workflowId"], body["run"]["workflowId"]) == ("chat-1", "w7", "w7")
    assert kas.audits == [("workflow.kas.start", "allowed")]


async def test_the_started_row_is_the_chats_last_row_after_a_launch(kas, tmp_path):
    # Given: an open chat on a live Kiro Agent session, with a row already in it
    _rt, sessions = _kas_session("w7")
    chat = _Chat(str(tmp_path))
    chat.append("user", "count my notes", "msg msg-u")

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the chat's last row is the Started row naming the run
    assert chat.rows[-1] == (
        "assistant",
        "Started workflow **count-notes** (run `w7`). Its steps run in Kiro Agent; step "
        "approvals appear in the run view. Kiro Agent posts a summary here when the run ends.",
        "msg msg-a",
    )


async def test_a_launch_into_a_chat_pause_all_holds_is_refused_unsent(kas, tmp_path, monkeypatch):
    from kiro_crew import crew_pause

    # Given: an open chat on a live Kiro Agent session, which Pause all holds
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path))
    monkeypatch.setattr(crew_pause, "holds_slot", lambda held: held is chat)

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: main's paused-crew refusal, and nothing reached Kiro Agent or the chat
    assert resp.status == 409
    assert body == {
        "error": "This crew is paused. Resume it from the Board.",
        "code": "crew_paused",
    }
    assert rt.calls == [] and chat.rows == [] and kas.audits == []


def _background_start(monkeypatch, sessions: _Sessions, provider) -> list[dict]:
    """Make the chat's background start register *provider* as its session; its calls' kwargs."""
    from kiro_crew.dashboard import chat_runner

    calls: list[dict] = []

    def schedule(_state, _slot, **kwargs):
        calls.append(kwargs)

        async def start() -> None:
            sessions.provider = provider

        return asyncio.get_running_loop().create_task(start())

    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", schedule)
    return calls


async def test_a_launch_into_a_chat_with_no_session_awaits_its_background_start(
    kas, tmp_path, monkeypatch
):
    # Given: an open chat whose process ended at the idle timeout, its session resumable
    rt, live = _kas_session()
    sessions = _Sessions(resumable=True)
    calls = _background_start(monkeypatch, sessions, live.provider)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: one background start resumed the session at once, and the run started on it
    assert len(calls) == 1
    assert (calls[0]["allow_resume"], calls[0]["debounce"]) == (True, 0.0)
    assert _new_params(rt)[0]["parentSessionId"] == "acp-parent"


async def test_a_launch_awaits_a_background_start_already_in_flight(kas, tmp_path, monkeypatch):
    # Given: an open chat with no session yet whose background start is in flight
    rt, live = _kas_session()
    sessions = _Sessions()
    calls = _background_start(monkeypatch, sessions, live.provider)
    gate = asyncio.Event()

    async def in_flight() -> None:
        await gate.wait()
        sessions.provider = live.provider

    chat = _Chat(
        str(tmp_path), _eager_spawn_task=asyncio.get_running_loop().create_task(in_flight())
    )

    # When: a run is launched in it, and once the route has found no session the
    # start registers one
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        post = asyncio.ensure_future(
            client.post("/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"})
        )
        await async_wait_until(lambda: sessions.reads == 1)
        gate.set()
        resp = await post
        assert resp.status == 200, await resp.text()

    # Then: no second start was made, and the run started on the session the first brought up
    assert calls == []
    assert _new_params(rt)[0]["parentSessionId"] == "acp-parent"


async def test_a_launch_where_no_session_comes_up_is_refused(kas, tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_runner

    # Given: an open chat with no session, whose background start stands down
    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", lambda *_a, **_k: None)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, _Sessions()))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the router's refusal names the missing session and the command to run again
    assert (resp.status, body["code"]) == (409, "kas_workflow_error")
    assert body["error"] == (
        "The workflow could not start: this chat has no running session. Send a message "
        "first, then start it again."
    )
    assert chat.rows == [] and kas.audits == []


async def test_a_pause_that_lands_while_the_session_starts_refuses_the_launch(
    kas, tmp_path, monkeypatch
):
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import chat_runner

    # Given: an open chat with no session, and Pause all pressed while its
    # background start brings the session up
    rt, live = _kas_session()
    sessions = _Sessions()
    held: list[object] = []

    def schedule(_state, slot, **_kwargs):
        async def start() -> None:
            held.append(slot)
            sessions.provider = live.provider

        return asyncio.get_running_loop().create_task(start())

    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", schedule)
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot in held)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: main's paused-crew refusal, and nothing reached Kiro Agent or the chat
    assert resp.status == 409
    assert body == {
        "error": "This crew is paused. Resume it from the Board.",
        "code": "crew_paused",
    }
    assert rt.calls == [] and chat.rows == [] and kas.audits == []


async def test_a_launch_into_a_chat_on_another_agent_is_refused_unsent(kas, tmp_path):
    # Given: an open chat whose live session runs on another agent
    rt, sessions = _kas_session()
    rt.acp_backend = "kiro"
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the router's refusal says to switch to Kiro Agent, and nothing was sent
    assert (resp.status, body["code"]) == (409, "kas_workflow_error")
    assert body["error"] == (
        "This chat is not running on Kiro Agent, so it cannot start a Kiro Workflow. "
        "Switch the agent to Kiro Agent and launch it again."
    )
    assert rt.calls == [] and chat.rows == []


@pytest.mark.parametrize(
    "first_turn, mark", [("FRESH", "replay"), ("RESUMED", "reinjection")], ids=["fresh", "resumed"]
)
async def test_a_launch_on_a_prewarmed_session_takes_its_first_turn_as_a_turn_would(
    kas, tmp_path, first_turn, mark
):
    # Given: an idle chat whose live session is a pre-warm no turn has claimed
    rt, sessions = _kas_session()
    sessions.first_turn = type(sessions.first_turn)[first_turn]
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the run started on it, its first-turn observation is taken, and its
    # session-start context is left to the chat's next turn
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert sessions.first_turn.name == "NOTHING_ARMED"
    assert sessions.marks == [mark]


async def test_a_prewarm_a_run_was_started_on_is_kept_and_read_as_claimed(tmp_path):
    from eager_spawn_helpers import _stub_factory

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session import SessionManager

    # Given: a real session manager holding a released pre-warm no turn has claimed
    cfg = KiroCrewConfig()
    cfg.agent.provider = "acp"
    cfg.session.pool_size = 0
    from kiro_crew.dashboard.chat_utils import effective_session_key

    mgr = SessionManager(cfg, provider_factory=_stub_factory())
    chat = _Chat(str(tmp_path))
    key = effective_session_key(chat)
    provider, _new, _resumed = await mgr.get_or_create(key, speculative=True)
    mgr.release(key)

    # When: the launch route leaves the session as a run's parent
    await kas_handlers._take_first_turn_for_the_run(SimpleNamespace(sessions=mgr), chat, provider)

    # Then: the pre-warm teardown keeps it, and the next claim reads it as in use
    # while still owing it the session-start context
    assert await mgr.remove_if_unclaimed(key) is False
    assert key in mgr._sessions
    _p, is_new, _r = await mgr.get_or_create(key)
    mgr.release(key)
    assert is_new is False
    assert mgr.provider_switch_replay_pending(key) is True


async def test_a_launch_into_a_chat_owing_a_reset_its_turn_holds_is_refused_unsent(kas, tmp_path):
    # Given: a chat whose turn runs on a live Kiro Agent session that owes a
    # project-change reset, which lands only when the turn ends
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path), running=True, _pending_reset_history_key="dashboard:chat-1")

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the no-session refusal, and nothing reached the session the reset will stop
    assert (resp.status, body["code"]) == (409, "kas_workflow_error"), body
    assert body["error"].startswith("The workflow could not start: this chat has no running")
    assert rt.calls == [] and chat.rows == []


async def test_a_launch_during_a_turn_starts_when_the_owed_reset_stops_nothing(kas, tmp_path):
    # Given: a chat whose turn runs on a live Kiro Agent session already in the
    # chat's project, owing a reset only the project pick armed, which its end
    # spends with no teardown
    rt, sessions = _kas_session()
    sessions.provider.cwd = str(tmp_path)
    chat = _Chat(
        str(tmp_path),
        running=True,
        _pending_reset_history_key="dashboard:chat-1",
        _pending_reset_project_only=True,
    )

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the run started on that session
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_an_idle_chats_owed_reset_lands_before_the_run_starts(kas, tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_runner

    # Given: an idle chat whose live session owes a project-change reset, and
    # whose background start brings up the session in the new project
    old_rt, sessions = _kas_session()
    new_rt, started = _kas_session()
    _background_start(monkeypatch, sessions, started.provider)
    chat = _Chat(str(tmp_path), _pending_reset_history_key="dashboard:chat-1")
    consumed = []

    async def consume(_state, slot, **_kwargs):
        consumed.append(slot.running)
        slot._pending_reset_history_key = None
        sessions.provider = None
        return True

    monkeypatch.setattr(chat_runner, "_consume_pending_reset", consume)

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the reset landed first and the run started on the session started after it
    assert consumed == [False]
    assert old_rt.calls == []
    assert [method for method, _p in new_rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_a_launch_on_a_session_left_on_a_previous_account_is_refused_unsent(
    kas, tmp_path, monkeypatch
):
    from kiro_crew.dashboard import chat_runner

    # Given: a chat whose live session the Kiro account check marked for retiring
    rt, sessions = _kas_session()
    checks = []

    async def check(state, **_kwargs):
        checks.append(state.sessions)
        sessions.retiring = True

    monkeypatch.setattr(chat_runner, "_retire_sessions_on_identity_change", check)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the account check ran first, and the launch got the no-session refusal unsent
    assert checks == [sessions]
    assert (resp.status, body["code"]) == (409, "kas_workflow_error"), body
    assert rt.calls == [] and chat.rows == []


class _ColdChat(_Chat):
    """A chat restored at gateway start: its transcript window is not read yet."""

    def __init__(self, project: str) -> None:
        super().__init__(project, window_pending=True, events=[])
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

    def append(self, role, content, cls="", **kwargs) -> None:
        self.events.append("started with the window pending" if self.window_pending else "started")
        super().append(role, content, cls, **kwargs)


def _app_with(chats: dict, sessions: _Sessions | None = None) -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(
        get_slot=chats.get, push_slots_update=lambda: None, sessions=sessions or _Sessions()
    )
    server._register_mcp_routes(app)
    return app


async def test_a_launch_reads_a_cold_chats_window_off_the_loop_before_it_starts(kas, tmp_path):
    # Given: a chat restored at gateway start, its window not read yet, on a live session
    rt, sessions = _kas_session()
    chat = _ColdChat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the window was read on a worker thread and loaded before the Started row
    assert chat.events == ["read off the loop", "loaded", "started"]
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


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
    rt, sessions = _kas_session()
    async with TestClient(TestServer(_app_with(chats, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the launch is refused as naming no open chat, and nothing reached Kiro Agent
    assert resp.status == 400 and body["code"] == "invalid_slot"
    assert "started" not in chat.events and rt.calls == []


def _busy_chat(tmp_path, monkeypatch):
    """A chat whose turn is running, the gateway state holding it, and the dashboard's app."""
    state, slot = _state(tmp_path), _slot("chat-1")
    slot.project = str(tmp_path)
    slot._turn_admission_reserved = True
    monkeypatch.setattr(state, "get_slot", lambda key: slot if key == "chat-1" else None)
    monkeypatch.setattr(state, "push_slots_update", lambda: None)
    app = web.Application()
    app["state"] = state
    server._register_mcp_routes(app)
    return state, slot, app


async def test_a_launch_into_a_busy_chat_starts_the_run_at_once_on_its_live_session(
    kas, tmp_path, monkeypatch
):
    # Given: a chat whose turn is running on a live Kiro Agent session
    state, slot, app = _busy_chat(tmp_path, monkeypatch)
    rt = FakeRuntime()
    ids = iter(["w1", "w2"])
    rt.answers[wire.METHOD_NEW] = lambda _p: {
        "workflowId": next(ids),
        "initialState": {"status": "running"},
    }
    monkeypatch.setattr(state.sessions, "get_provider", lambda _key: ChatProvider(rt))
    monkeypatch.setattr(state.sessions, "is_provider_alive", AsyncMock(return_value=True))

    # When: two runs are launched before the turn ends
    async with TestClient(TestServer(app)) as client:
        answers = []
        for _ in range(2):
            resp = await client.post(
                "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
            )
            answers.append((resp.status, (await resp.json())["workflowId"]))

    # Then: both reached Kiro Agent at once under the chat's session, and nothing was queued
    assert answers == [(200, "w1"), (200, "w2")]
    assert [p["parentSessionId"] for p in _new_params(rt)] == ["acp-parent", "acp-parent"]
    assert not slot._queue


async def test_a_reconnect_queued_behind_a_busy_turn_drains_alone(kas, tmp_path, monkeypatch):
    # Given: a busy chat, with queued messages set to merge into one turn
    state, slot, _app = _busy_chat(tmp_path, monkeypatch)

    async def no_turn(*_args, **_kwargs):
        return None

    # When: a reconnect is sent before the turn ends, between two messages of the person's
    assert slot.enqueue_or_run_prompt("also check the docs", no_turn, state) is False
    assert await kas_handlers._send_reconnect(state, kas.router, "chat-1") is True
    assert slot.enqueue_or_run_prompt("and the tests", no_turn, state) is False
    turns = []
    while slot._queue:
        text, consumed = _dequeue_next_message(slot, merge_enabled=True)
        turns.append((len(consumed), router_mod.KasWorkflowRouter.is_turn_action(text)))

    # Then: the reconnect is a turn of its own that the chat answers, merged with neither
    assert turns == [(1, False), (1, True), (1, False)]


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
