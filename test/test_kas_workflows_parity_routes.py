"""The ``/api/workflows/kas`` parity routes, through the real route table.

Owner and engine checks are the existing ``_refusal`` (stubbed here; it is
pinned by the routes that already use it). Each test drives the route the
dashboard calls and reads the KAS verb the fake process received.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _slot, _state
from kas_workflow_helpers import (
    LOOP_PLAN,
    ChatProvider,
    FakeRuntime,
    chat_resolves_as,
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
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import router_gate, router_launch, wire
from kiro_crew.kas_workflows.router_base import RunOrigin
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, until_parked

pytestmark = pytest.mark.asyncio


@pytest.fixture
def kas(monkeypatch):
    router = make_router(audit=lambda **_k: None)
    refusals: list[str] = []

    async def no_refusal(_request, operation, **_kw):
        refusals.append(operation)
        return None

    audits: list[tuple[str, str]] = []
    chat_resolves_as(monkeypatch, "kirocrew")
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_handlers, "_refusal", no_refusal)
    monkeypatch.setattr(
        kas_handlers, "_audit_authorization", lambda _r, op, outcome: audits.append((op, outcome))
    )
    return SimpleNamespace(router=router, refusals=refusals, audits=audits)


def _app(user: str = "") -> web.Application:
    """The real route table; every request is *user*'s, when one is named."""

    @web.middleware
    async def _signed_in(request, handler):
        if user:
            request["app"], request["user"] = "", user
        return await handler(request)

    app = web.Application(middlewares=[_signed_in])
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
    name_chat_session(kas.router, "chat-1", "acp-parent")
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
    name_chat_session(kas.router, "chat-1", "acp-parent")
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


#: Each route that says what a run does next: its path, its body and the state of run ``w1``.
_DIRECTS = {
    "reply": ("runs/w1/steps/a/reply", {"text": "Wipe it."}, parallel_state),
    "resume": ("runs/w1/resume", {}, parallel_state),
    "restart": ("runs/w1/restart", {}, failed_state),
    "retry": ("runs/w1/retry", {}, failed_state),
    "grant": ("runs/w1/steps/loop/grant", {"iterations": 1}, loop_state),
    "complete": ("runs/w1/steps/loop/complete", {"status": "completed"}, loop_state),
    "question": ("questions/{key}", {"answers": {"tc-9": "Postgres"}}, parallel_state),
    # These two say nothing of it.
    "pause": ("runs/w1/pause", {}, parallel_state),
    "dismiss": ("questions/{key}", {"dismiss": True}, parallel_state),
}


@pytest.mark.parametrize("user", ["local-app", "p_made_up"], ids=["owner", "teammate"])
@pytest.mark.parametrize("route", list(_DIRECTS))
async def test_a_teammate_who_directs_a_run_takes_it_out_of_the_chats_mode(kas, route, user):
    """Before Kiro Agent gets the frame, since the step may ask at once; the owner's request
    leaves the run as it was."""
    path, body, state = _DIRECTS[route]
    rt = driven(kas.router, state(), LOOP_PLAN)
    seen: list[RunOrigin] = []

    def _taken(_params):
        seen.append(router_gate._run_origin(kas.router, "w1"))
        return {"updated": True}

    rt.answers = dict.fromkeys(
        (
            wire.METHOD_SESSION_PROMPT,
            wire.METHOD_RESUME,
            wire.METHOD_INVOKE,
            wire.METHOD_RETRY,
            wire.METHOD_UPDATE,
            wire.METHOD_PAUSE,
        ),
        _taken,
    )
    if route == "reply":
        _park_step_a(kas, rt)
    if "{key}" in path:
        name_chat_session(kas.router, "chat-1", "acp-parent")
        kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
        kas.router.sink_for(rt).on_step_request(
            5, "sa", "session/request_permission", question_request()
        )
        await async_wait_until(lambda: kas.router.questions(), timeout=FALLBACK_TIMEOUT_SECS)
        path = path.format(key=kas.router.questions()[0]["key"])
    router_gate._note_run_origin(kas.router, "w1", RunOrigin.CHAT)
    async with TestClient(TestServer(_app(user))) as client:
        resp = await client.post(f"/api/workflows/kas/{path}", json=body)
        assert resp.status == 200, await resp.text()

    keeps = user == "local-app" or route in ("pause", "dismiss")
    expected = RunOrigin.CHAT if keeps else RunOrigin.OUTSIDE
    assert router_gate._run_origin(kas.router, "w1") is expected
    assert seen == ([] if "{key}" in _DIRECTS[route][0] else [expected])


@pytest.mark.parametrize("relayed", [False, True], ids=["dashboard", "relayed_pane"])
async def test_the_approval_route_says_whether_a_yes_may_last(kas, relayed):
    kas.router.answer = AsyncMock()
    headers = {PANE_RELAY_MARKER: "1"} if relayed else {}
    async with TestClient(TestServer(_app("local-app"))) as client:
        resp = await client.post(
            "/api/workflows/kas/approvals/k", json={"optionId": "yes"}, headers=headers
        )
        assert resp.status == 200, await resp.text()
    kas.router.answer.assert_awaited_once_with("k", "yes", standing=not relayed, still=None)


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
    # Given: step a of a driven run of chat-1 holds a permission request for the person
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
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
        fields = {
            "running": False,
            "_pending_reset_history_key": None,
            "_pending_discard_conversation_key": None,
            "_deferred_model_switch_key": "",
            "_pending_model_pick": None,
            "_eager_spawn_task": None,
            "agent": "",
            "model": "",
            "reasoning_effort": "",
            "memory_store": "",
            "_memory_assignment_from_history": False,
            "workspace": "",
            "agent_kind": "",
            "workflow_launch": "",
            "_approve_for_me_missed_restarts": 0,
            "app_agent_owner": "",
            "_app": "",
            "_effort_overlay_clear": False,
            # Times the chat dropped what it recorded about a session a reset ended.
            "model_state_forgotten": 0,
        }
        fields.update(extra)
        super().__init__(key="chat-1", project=project, rows=[], memory_mode="", **fields)

    def append(self, role, content, cls="", **_kwargs) -> None:
        self.rows.append((role, content, cls))

    def enqueue_or_run_prompt(self, *_args, **_kwargs) -> bool:
        raise AssertionError("a launch queues no turn")

    def latch_crew_log_previous(self, *_args, **_kwargs) -> None:
        pass

    def forget_session_model_state(self) -> None:
        self.model_state_forgotten += 1


class _Sessions:
    """The session registry: *provider* is the chat's live session, or there is none.

    ``first_turn`` is that session's first-turn observation (a pre-warm no turn
    claimed holds FRESH or RESUMED), and ``marks`` the session-start context
    marks left for the next turn; a launch leaves both to that turn's claim.
    ``starts`` is the provider a claim of the key brings up (None: the agent does
    not start), ``saved`` whether the chat has a saved session to resume,
    ``claims`` the keywords of each claim made, and ``removed`` each key whose
    session was removed.
    """

    def __init__(
        self,
        provider=None,
        *,
        resumable: bool = False,
        first_turn: str = "",
        saved: bool = False,
        starts=None,
    ) -> None:
        from kiro_crew.session_parts.record import FirstTurnState

        self.provider = provider
        self.resumable = resumable
        self.retiring = False
        self.reads = 0
        self.first_turn = FirstTurnState[first_turn or "NOTHING_ARMED"]
        self.marks: list[str] = []
        self.saved = saved
        self.starts = starts
        self.claims: list[dict] = []
        self.released = 0
        self.removed: list[str] = []
        self.forgot_unused_start: list[bool] = []

    async def get_or_create(self, key, **kwargs):
        """A claim answered as the session manager answers a speculative one.

        A speculative resume of a chat with no saved session is refused, and so is a
        speculative fresh start of one that has a saved session
        (``session_allocation_parts/get_or_create.py``, the speculative refusals).
        """
        from kiro_crew.session import SpeculativeResumeRefused

        self.claims.append(kwargs)
        resume = bool(kwargs.get("speculative_resume"))
        if kwargs.get("speculative") and resume != self.saved:
            raise SpeculativeResumeRefused(key)
        if self.starts is None:
            raise RuntimeError("the agent did not start")
        self.starts.cwd = kwargs.get("cwd")
        self.provider = self.starts
        return self.starts, True, resume

    def get_mirror_link(self, _key) -> None:
        """The chat is linked to no channel."""

    def mirror_accepts_inbound(self, _key) -> bool:
        return False

    def release(self, _key) -> None:
        self.released += 1

    async def remove(self, key, *, forget_unused_start=False) -> None:
        self.removed.append(key)
        self.forgot_unused_start.append(forget_unused_start)
        self.provider = None

    def allocation_requested_model(self, _key) -> str:
        return ""

    def get_provider(self, _key):
        self.reads += 1
        return self.provider

    async def is_provider_alive(self, _key):
        return True if self.provider is not None else None

    def resumable_hint(self, _key) -> bool:
        return self.resumable

    def is_retiring(self, _key) -> bool:
        return self.retiring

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
        {"task": "x" * (router_launch._MAX_LAUNCH_FIELD_CHARS + 1)},
        {"task": "x" * (16 * 1024 + 1)},
        {"x" * (router_launch._MAX_LAUNCH_FIELD_CHARS + 1): "v"},
        {f"k{i}": "v" for i in range(router_launch.MAX_LAUNCH_INPUTS + 1)},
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
        "Started workflow **count-notes** (run `w7`). When a step needs your approval, the "
        "request appears in this chat. Kiro Agent posts a summary here when the run ends.",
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


def _own_start(monkeypatch) -> list[bool]:
    """Resolve a chat's session start with no config read; the resume each start was asked for.

    The resolution itself is the background start's, tested with it; the launch
    route's claim is built from what this answers, as for any chat on the default
    agent.
    """
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.state_parts.slot_session import CrewLogPrevious

    asked: list[bool] = []

    async def start(_state, slot, _key, *, allow_resume):
        asked.append(allow_resume)
        return chat_runner._SlotSessionStart(
            chat_runner._slot_binding(slot), "kirocrew", "", "", "default"
        )

    async def no_predecessor(*_args):
        return CrewLogPrevious(sid="", undecided=False)

    monkeypatch.setattr(chat_runner, "_slot_session_start", start, raising=False)
    monkeypatch.setattr(chat_runner, "_slot_predecessor_store", no_predecessor)
    return asked


def _claimed(sessions: _Sessions) -> list[tuple[bool, bool, str]]:
    """Each claim's ``speculative``, ``speculative_resume`` and folder."""
    return [
        (claim.get("speculative"), claim.get("speculative_resume"), claim.get("cwd"))
        for claim in sessions.claims
    ]


async def test_a_launch_into_a_chat_with_no_session_resumes_its_saved_session_itself(
    kas, tmp_path, monkeypatch
):
    # Given: an open chat whose process ended at the idle timeout, its session saved
    rt, live = _kas_session()
    sessions = _Sessions(resumable=True, saved=True, starts=live.provider)
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the route resumed the saved session itself with one speculative claim it
    # gave back, and the run started on it
    assert _claimed(sessions) == [(True, True, str(tmp_path))]
    assert sessions.released == 1
    assert _new_params(rt)[0]["parentSessionId"] == "acp-parent"


async def test_a_launch_awaits_a_background_start_already_in_flight(kas, tmp_path, monkeypatch):
    # Given: an open chat with no session yet whose background start is in flight
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    from kiro_crew.dashboard import kas_local_commands

    _own_start(monkeypatch)
    gate = asyncio.Event()

    async def in_flight() -> None:
        await gate.wait()
        sessions.provider = live.provider

    chat = _Chat(
        str(tmp_path), _eager_spawn_task=asyncio.get_running_loop().create_task(in_flight())
    )
    found: list[object] = []
    inspect = kas_local_commands._inspect_live_provider

    async def inspected(state, key):
        found.append(await inspect(state, key))
        return found[-1]

    monkeypatch.setattr(kas_local_commands, "_inspect_live_provider", inspected)

    # When: a run is launched in it, and once the route has found no session the
    # start registers one
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        post = asyncio.ensure_future(
            client.post("/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"})
        )
        await async_wait_until(lambda: found == [None])
        gate.set()
        resp = await post
        assert resp.status == 200, await resp.text()

    # Then: the route made no claim of its own, and the run started on the session the
    # start brought up
    assert sessions.claims == []
    assert _new_params(rt)[0]["parentSessionId"] == "acp-parent"


async def test_a_launch_does_not_wait_for_a_start_held_for_the_boot_mcp_apply(
    kas, tmp_path, monkeypatch
):
    # Given: an open chat whose background start is parked on the boot's MCP hold
    from kiro_crew.mcp_gateway import live_manager

    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    live_manager.hold_starts_until_boot_apply()
    held = asyncio.get_running_loop().create_task(live_manager.wait_for_boot_apply("chat-1"))
    await until_parked(live_manager._BOOT_APPLY)
    chat = _Chat(str(tmp_path), _eager_spawn_task=held)

    # When: a run is launched in it before the hold is released
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the held start was cancelled, and the route's own claim started the run
    assert held.cancelled()
    assert len(sessions.claims) == 1
    assert _new_params(rt)[0]["parentSessionId"] == "acp-parent"


async def test_a_launch_where_no_session_comes_up_is_refused(kas, tmp_path, monkeypatch):
    # Given: an open chat with no session, whose agent fails to start
    sessions = _Sessions()
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the one claim failed, and the refusal names the missing session and asks
    # for a message first
    assert len(sessions.claims) == 1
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

    # Given: an open chat with no session, and Pause all pressed while the launch's
    # claim brings the session up
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    held: list[object] = []
    chat = _Chat(str(tmp_path))
    claim = sessions.get_or_create

    async def claim_while_paused(key, **kwargs):
        held.append(chat)
        return await claim(key, **kwargs)

    sessions.get_or_create = claim_while_paused
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot in held)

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


@pytest.mark.parametrize("first_turn", ["FRESH", "RESUMED"], ids=["fresh", "resumed"])
async def test_a_launch_on_a_prewarmed_session_leaves_its_first_claim_to_the_chats_next_turn(
    kas, tmp_path, first_turn
):
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.kas_workflow_triggers import idle_held_sessions

    # Given: an idle chat whose live session is a pre-warm no turn has claimed
    rt, sessions = _kas_session()
    sessions.first_turn = type(sessions.first_turn)[first_turn]
    chat = _Chat(str(tmp_path))
    app = _app_with({"chat-1": chat}, sessions)

    # When: a run is launched in it
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        assert resp.status == 200, await resp.text()

    # Then: the run started on it; the session's first claim, with its session-start
    # context and first-claim rows, is still the chat's next turn's; and the idle
    # hold, which the pre-warm teardown reads, names the session while the run runs
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert sessions.first_turn.name == first_turn
    assert sessions.marks == []
    assert idle_held_sessions(app["state"]) == {effective_session_key(chat)}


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


async def test_a_launch_into_a_chat_owing_a_conversation_discard_is_refused_unsent(kas, tmp_path):
    # Given: a chat whose turn runs on a live Kiro Agent session that owes a
    # conversation discard (the reset_conversation directive), which tears the
    # session down when the turn ends
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path), running=True, _pending_discard_conversation_key="dashboard:chat-1")

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the no-session refusal, and nothing reached the session the discard will stop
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


async def _launch(chat: _Chat, sessions) -> tuple[int, dict]:
    """POST one launch in *chat* on *sessions*; its status and JSON body."""
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        return resp.status, await resp.json()


async def test_a_new_chat_whose_project_was_picked_during_its_first_start_runs_there(
    kas, tmp_path, monkeypatch
):
    from kiro_crew.dashboard import chat_runner

    # Given: a new chat with no session, whose project was picked while its first
    # start ran; the pick replaced that start, so the reset it owes has nothing
    # registered to land on and stays owed
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    monkeypatch.setattr(chat_runner, "_consume_pending_reset", AsyncMock(return_value=False))
    chat = _Chat(
        str(tmp_path),
        _pending_reset_history_key="dashboard:chat-1",
        _pending_reset_project_only=True,
    )

    # When: /workflow-run is posted in it
    status, body = await _launch(chat, sessions)

    # Then: the route started a fresh session in the picked folder and the run on it,
    # and the owed reset stops nothing on that session
    assert status == 200, body
    assert _claimed(sessions) == [(True, False, str(tmp_path))]
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert not chat_runner._owed_teardown_stops_session(SimpleNamespace(sessions=sessions), chat)


async def test_a_new_chat_whose_project_was_picked_after_its_first_start_starts_fresh(
    kas, tmp_path, monkeypatch
):
    # Given: a new chat whose first session the project pick tore down; the resume
    # hint the teardown left names no saved session, so the resume start the
    # composer's focus asked for was refused
    rt, live = _kas_session()
    sessions = _Sessions(resumable=True, starts=live.provider)
    asked = _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))

    # When: /workflow-run is posted in it
    status, body = await _launch(chat, sessions)

    # Then: the route's resume was refused once, its fresh start in the picked folder
    # came up, and the run started on it
    assert status == 200, body
    assert asked == [True]
    assert _claimed(sessions) == [(True, True, str(tmp_path)), (True, False, str(tmp_path))]
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


async def test_the_first_message_after_a_launch_that_started_the_session_is_its_first_claim(
    kas, tmp_path, monkeypatch
):
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.session import SessionManager

    # Given: a new chat with no session, on a real session manager whose agent
    # process is a Kiro Agent session
    rt, _live = _kas_session()
    cfg = KiroCrewConfig()
    cfg.agent.provider = "acp"
    cfg.session.pool_size = 0

    def factory(session_key=None, agent=None, channel_id=None, **_kwargs):
        provider = AsyncMock()
        provider.client = ChatProvider(rt).client
        provider.context_usage_pct = lambda: 0.0
        provider.is_alive.return_value = True
        provider.is_process_alive = lambda: True
        return provider

    sessions = SessionManager(cfg, provider_factory=factory)
    _own_start(monkeypatch)
    monkeypatch.setattr(chat_runner, "_retire_sessions_on_identity_change", AsyncMock())
    chat = _Chat(str(tmp_path))

    # When: a run is launched in it, and the chat's first message then claims the session
    try:
        status, body = await _launch(chat, sessions)
        _provider, is_new, resumed = await asyncio.wait_for(
            sessions.get_or_create("dashboard:chat-1"), FALLBACK_TIMEOUT_SECS
        )
        sessions.release("dashboard:chat-1")
    finally:
        await sessions.close_all()

    # Then: the run started on the session the launch brought up, and the message's
    # claim is that session's first, the observation its first-claim rows are written on
    assert status == 200, body
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert (is_new, resumed) == (True, False)


def _shared_crew_admission(monkeypatch, _chat) -> None:
    from kiro_crew.shared_crew import turn_gate

    monkeypatch.setattr(turn_gate, "admission_on", AsyncMock(return_value=True))


def _session_environment(monkeypatch, _chat) -> None:
    from kiro_crew import session_environment

    monkeypatch.setattr(session_environment, "session_environments_enabled", lambda: True)
    monkeypatch.setattr(
        session_environment, "_choices", lambda: SimpleNamespace(get=lambda _key: "coder")
    )


def _app_binding(_monkeypatch, chat) -> None:
    chat.app_agent_owner = "notes/helper"
    chat.agent = "helper"


@pytest.mark.parametrize(
    "hold",
    [_shared_crew_admission, _session_environment, _app_binding],
    ids=["shared-crew-admission", "session-environment", "app-binding"],
)
async def test_a_launch_that_a_turn_would_hold_before_its_claim_starts_nothing(
    kas, tmp_path, monkeypatch, hold
):
    # Given: a chat with no session in a state where a turn waits or sets something up
    # before its claim: fair admission on, a session environment bound, an app binding
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    asked = _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))
    hold(monkeypatch, chat)

    # When: a run is launched in it
    status, body = await _launch(chat, sessions)

    # Then: today's no-session refusal, and nothing was resolved, started or sent
    assert (status, body["code"]) == (409, "kas_workflow_error"), body
    assert body["error"].startswith("The workflow could not start: this chat has no running")
    assert asked == [] and sessions.claims == []
    assert rt.calls == [] and chat.rows == []


async def test_a_new_chat_owing_a_reset_besides_a_project_pick_is_refused_unsent(
    kas, tmp_path, monkeypatch
):
    from kiro_crew.dashboard import chat_runner

    # Given: a chat with no session that owes a reset a model change set, which lands
    # on the next session registered under its key
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    monkeypatch.setattr(chat_runner, "_consume_pending_reset", AsyncMock(return_value=False))
    chat = _Chat(str(tmp_path), _pending_reset_history_key="dashboard:chat-1")

    # When: a run is launched in it
    status, body = await _launch(chat, sessions)

    # Then: the no-session refusal, and no session was started for that reset to stop
    assert (status, body["code"]) == (409, "kas_workflow_error"), body
    assert sessions.claims == [] and rt.calls == [] and chat.rows == []


async def test_a_launch_starts_the_chats_session_with_background_starts_off_as_the_persons_own_act(
    kas, tmp_path, monkeypatch
):
    from kiro_crew.config import live as live_config
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    # Given: a chat with no session, on a gateway whose config turns background starts
    # off (session.eager_spawn); every other test here runs with the config watcher
    # not primed, which the background start reads the same way
    cfg = KiroCrewConfig(agents={"default": KiroCrewAgentConfig()})
    cfg.session.eager_spawn = False
    live_config.watch().prime(cfg)
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))

    # When: the person launches a run in it
    status, body = await _launch(chat, sessions)

    # Then: the launch, the person's own act and not a speculative start, started the
    # chat's session as a turn would, and the run started on it
    assert status == 200, body
    assert _claimed(sessions) == [(True, False, str(tmp_path))]
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]


@pytest.mark.parametrize("stand_down", ["start-cap", "backoff"])
async def test_a_launch_starts_the_session_where_only_the_background_start_stands_down(
    kas, tmp_path, monkeypatch, stand_down
):
    from kiro_crew.dashboard import chat_runner

    # Given: a chat with no session in a state only the background start stands down
    # for: its handshake cap taken, or its failed starts backing it off
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))
    if stand_down == "start-cap":
        taken = asyncio.Semaphore(1)
        await taken.acquire()
        monkeypatch.setattr(chat_runner, "_eager_spawn_sem", taken)
    elif stand_down == "backoff":
        chat._eager_spawn_failures = chat_runner._EAGER_SPAWN_FAILURE_CAP

    # When: a run is launched in it
    status, body = await _launch(chat, sessions)

    # Then: the route started the session as a turn would, the run started on it, and
    # the failed starts are forgotten
    assert status == 200, body
    assert len(sessions.claims) == 1
    assert [method for method, _p in rt.calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert getattr(chat, "_eager_spawn_failures", 0) == 0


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


async def test_a_launch_into_a_chat_closed_while_its_session_starts_keeps_no_session(
    kas, tmp_path, monkeypatch
):
    # Given: an open chat with no session, closed while the launch's claim brings its
    # session up, so the close found nothing registered to remove
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))
    chats = {"chat-1": chat}
    claim = sessions.get_or_create

    async def claim_while_closed(key, **kwargs):
        chats.pop("chat-1")
        return await claim(key, **kwargs)

    sessions.get_or_create = claim_while_closed

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with(chats, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the launch is refused as naming no open chat, the session the claim
    # registered was removed with its resume pointer, not given back, and no run started
    assert resp.status == 400 and body["code"] == "invalid_slot"
    assert sessions.removed == ["dashboard:chat-1"] and sessions.released == 0
    assert sessions.provider is None and sessions.forgot_unused_start == [True]
    assert rt.calls == [] and chat.rows == [] and kas.audits == []


async def test_a_launch_whose_chat_changes_model_while_its_session_starts_keeps_no_session(
    kas, tmp_path, monkeypatch
):
    # Given: an open chat with no session, whose model an app switches while the
    # launch's claim brings its session up (an app's switch takes no switch lock and,
    # with nothing registered, owes no reset), so that session runs the old model
    rt, live = _kas_session()
    sessions = _Sessions(starts=live.provider)
    _own_start(monkeypatch)
    chat = _Chat(str(tmp_path))
    claim = sessions.get_or_create

    async def claim_while_switched(key, **kwargs):
        chat.model = "m-2"
        return await claim(key, **kwargs)

    sessions.get_or_create = claim_while_switched

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: the no-session refusal, the session the claim registered was removed
    # with its resume pointer, not given back, and no run started
    assert (resp.status, body.get("code")) == (409, "kas_workflow_error"), body
    assert body["error"] == (
        "The workflow could not start: this chat has no running session. Send a message "
        "first, then start it again."
    )
    assert sessions.removed == ["dashboard:chat-1"] and sessions.released == 0
    assert sessions.provider is None and sessions.forgot_unused_start == [True]
    assert rt.calls == [] and chat.rows == [] and kas.audits == []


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


async def test_a_pause_pressed_while_the_teammate_note_saves_refuses_the_launch(
    kas, tmp_path, monkeypatch
):
    from kiro_crew import crew_pause

    # Given: an idle open chat on a live session, and Pause all pressed while the
    # teammate's note in it saves
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path))
    held: list[object] = []
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot in held)

    async def noted_while_paused(_request, workflow_id="", slot_key=""):
        held.append(chat)
        return None

    monkeypatch.setattr(kas_handlers, "_noted", noted_while_paused)

    # When: a run is launched in it
    async with TestClient(TestServer(_app_with({"chat-1": chat}, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()

    # Then: main's paused-crew refusal, and nothing reached Kiro Agent or the chat
    assert (resp.status, body["code"]) == (409, "crew_paused")
    assert rt.calls == [] and chat.rows == []


async def test_a_chat_closed_while_the_teammate_note_saves_refuses_the_launch(
    kas, tmp_path, monkeypatch
):
    rt, sessions = _kas_session()
    chat = _Chat(str(tmp_path))
    chats = {"chat-1": chat}

    async def noted_then_closed(_request, workflow_id="", slot_key=""):
        chats.pop("chat-1")
        return None

    monkeypatch.setattr(kas_handlers, "_noted", noted_then_closed)
    async with TestClient(TestServer(_app_with(chats, sessions))) as client:
        resp = await client.post(
            "/api/workflows/kas/runs", json={"slot": "chat-1", "source": "bundled://x"}
        )
        body = await resp.json()
    assert (resp.status, body["code"]) == (400, "invalid_slot")
    assert rt.calls == []


async def test_an_approval_whose_answerer_lost_access_meanwhile_stays_held(kas):
    """The router asks the press's recheck after its waits: False records no grant and
    sends no answer, and the approval stays held."""
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(
        14, "sa", "session/request_permission", _permission_request()
    )
    await async_wait_until(lambda: kas.router.approvals(), timeout=FALLBACK_TIMEOUT_SECS)
    key = kas.router.approvals()[0]["key"]
    with pytest.raises(router_mod.KasWorkflowError):
        await kas.router.answer(key, "yes", still=lambda: False)
    assert rt.responses == []


async def test_a_question_whose_answerer_lost_access_meanwhile_stays_held(kas):
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(
        15, "sa", "session/request_permission", question_request()
    )
    await async_wait_until(lambda: kas.router.questions(), timeout=FALLBACK_TIMEOUT_SECS)
    key = kas.router.questions()[0]["key"]
    with pytest.raises(router_mod.KasWorkflowError):
        await kas.router.answer_question(key, {"tc-9": "Postgres"}, still=lambda: False)
    assert rt.responses == []


@pytest.mark.parametrize("prompt", ["approval", "question"])
async def test_access_that_ends_while_the_answer_waits_for_the_write_sends_nothing(
    kas, prompt, monkeypatch
):
    """The recheck runs under the runtime's write lock: access that ends while the answer
    waits there sends nothing."""
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    request = _permission_request() if prompt == "approval" else question_request()
    kas.router.sink_for(rt).on_step_request(16, "sa", "session/request_permission", request)
    held = kas.router.approvals if prompt == "approval" else kas.router.questions
    await async_wait_until(held, timeout=FALLBACK_TIMEOUT_SECS)
    key = held()[0]["key"]
    admitted = [True]
    real = rt.send_response

    async def revoked_at_the_lock(request_id, result, **kwargs):
        admitted[0] = False  # the revoke lands while the write waits for its lock
        return await real(request_id, result, **kwargs)

    rt.send_response = revoked_at_the_lock
    retired: list = []
    monkeypatch.setattr(kas.router, "_retire", lambda k: retired.append(k))
    with pytest.raises(router_mod.KasWorkflowError):
        if prompt == "approval":
            await kas.router.answer(key, "yes", still=lambda: admitted[0])
        else:
            await kas.router.answer_question(key, {"tc-9": "Postgres"}, still=lambda: admitted[0])
    assert rt.responses == []
    # Nothing was written: the request is still owed, and the owner can answer it.
    assert [p["key"] for p in held()] == [key]
    assert retired == []  # its notice stays unread


async def _held_prompt(kas, prompt: str, request_id: int) -> tuple[Any, str, Any]:
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    request = _permission_request() if prompt == "approval" else question_request()
    kas.router.sink_for(rt).on_step_request(request_id, "sa", "session/request_permission", request)
    held = kas.router.approvals if prompt == "approval" else kas.router.questions
    await async_wait_until(held, timeout=FALLBACK_TIMEOUT_SECS)
    return rt, held()[0]["key"], held


async def _answer(kas, prompt: str, key: str, still: Any = None) -> None:
    if prompt == "approval":
        await kas.router.answer(key, "yes", still=still)
    else:
        await kas.router.answer_question(key, {"tc-9": "Postgres"}, still=still)


@pytest.mark.parametrize("prompt", ["approval", "question"])
async def test_an_answer_refused_at_the_write_is_logged_as_not_delivered(kas, prompt):
    """The person's answer is logged before the send; refused at the write, a second
    row on the same request id says nothing reached the step."""
    rows: list[dict] = []
    kas.router._audit = lambda **kw: rows.append(kw)
    rt, key, _held = await _held_prompt(kas, prompt, 18)

    with pytest.raises(router_mod.KasWorkflowError):
        await _answer(kas, prompt, key, still=lambda: False)

    assert rt.responses == []
    await async_wait_until(lambda: len(rows) >= 2, timeout=FALLBACK_TIMEOUT_SECS)
    answered, undelivered = rows[-2], rows[-1]
    assert answered["outcome"] in ("approved", "accept")
    assert (undelivered["outcome"], undelivered["metadata"]["reason"]) == (
        "not_delivered",
        "access_ended",
    )
    assert undelivered["request_id"] == answered["request_id"]


@pytest.mark.parametrize("prompt", ["approval", "question"])
async def test_an_answer_to_a_dead_session_is_logged_as_not_delivered(kas, prompt):
    rows: list[dict] = []
    kas.router._audit = lambda **kw: rows.append(kw)
    rt, key, _held = await _held_prompt(kas, prompt, 20)
    rt.alive = False

    with pytest.raises(router_mod.KasWorkflowError):
        await _answer(kas, prompt, key)

    assert rt.responses == []
    await async_wait_until(
        lambda: rows and rows[-1]["outcome"] == "not_delivered", timeout=FALLBACK_TIMEOUT_SECS
    )
    assert rows[-1]["metadata"]["reason"] == "session_gone"


@pytest.mark.parametrize("prompt", ["approval", "question"])
async def test_an_answer_whose_drain_stalls_is_written_once_and_logged_unconfirmed(kas, prompt):
    """The pipe took the frame, then its drain failed: the answer is not reported as
    unanswered (nor sent again), and the log says its delivery is unconfirmed."""
    rows: list[dict] = []
    kas.router._audit = lambda **kw: rows.append(kw)
    rt, key, held = await _held_prompt(kas, prompt, 19)
    real = rt.send_response

    async def stalled_after_the_write(request_id, result, **kwargs):
        await real(request_id, result, **kwargs)
        raise RuntimeError("stdin stalled while draining")

    rt.send_response = stalled_after_the_write

    await _answer(kas, prompt, key)

    assert len(rt.responses) == 1
    assert held() == []
    await async_wait_until(
        lambda: rows and rows[-1]["outcome"] == "delivery_unconfirmed",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (rows[-1]["outcome"], rows[-1]["metadata"]["reason"]) == (
        "delivery_unconfirmed",
        "drain_stalled",
    )


async def test_a_teammates_refused_question_answer_changes_no_step_state(kas, monkeypatch):
    """Refused at the write, an outside answer notes nothing on the run: its mode and
    step grants stay."""
    from kiro_crew.kas_workflows import router_gate

    noted: list[str] = []
    monkeypatch.setattr(router_gate, "_note_outside", lambda _r, wf: noted.append(wf))
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(
        17, "sa", "session/request_permission", question_request()
    )
    await async_wait_until(kas.router.questions, timeout=FALLBACK_TIMEOUT_SECS)
    key = kas.router.questions()[0]["key"]
    with pytest.raises(router_mod.KasWorkflowError):
        await kas.router.answer_question(
            key, {"tc-9": "Postgres"}, owners=False, still=lambda: False
        )
    assert noted == [] and rt.responses == []


@pytest.mark.parametrize("outside_already", [False, True], ids=["first", "again"])
async def test_an_outside_answer_meanwhile_ends_the_owners_in_flight_always(
    kas, monkeypatch, outside_already
):
    """An outside answer that ends a run's "Always" while the owner's own "Always" waits
    on its audit ends that one too: it is not recorded at its frame write."""
    rt = driven(kas.router, parallel_state())
    name_chat_session(kas.router, "chat-1", "acp-parent")
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    request = _permission_request()
    request["options"].insert(1, {"optionId": "always", "kind": "allow_always", "name": "Always"})
    kas.router.sink_for(rt).on_step_request(18, "sa", "session/request_permission", request)
    await async_wait_until(kas.router.approvals, timeout=FALLBACK_TIMEOUT_SECS)
    key = kas.router.approvals()[0]["key"]
    workflow_id = kas.router._pending[key].workflow_id
    if outside_already:
        # Each outside answer counts, not only the first one to make the run another's.
        router_mod._r_gate._note_outside(kas.router, workflow_id)
    real = kas.router._audit_person_answer

    async def audit_then_outside(*args, **kwargs):
        await real(*args, **kwargs)
        router_mod._r_gate._note_outside(kas.router, workflow_id)

    monkeypatch.setattr(kas.router, "_audit_person_answer", audit_then_outside)
    recorded: list = []
    monkeypatch.setattr(kas.router, "_record_step_grant", lambda *a: recorded.append(a))
    await kas.router.answer(key, "always")
    assert recorded == []


async def test_an_answer_the_pipe_never_took_changes_nothing(kas):
    """The answer's effects run once the pipe took the frame: a runtime that died while
    the answer waited for the lock writes nothing, and nothing changes."""
    from kiro_crew.kas_workflows import router_answers

    effects: list[str] = []

    class _Died:
        def is_alive(self) -> bool:
            return True

        async def send_response(self, _rid, _result, *, withdrawal_check=None, on_written=None):
            withdrawal_check()  # the claim is taken under the lock ...
            raise RuntimeError("runtime is dead")  # ... and the dead-runtime check refuses

    import weakref

    died = _Died()
    claim = router_answers.AnswerClaim(
        session_id="sa",
        request_id=7,
        method="session/request_permission",
        runtime=weakref.ref(died),
        stopped={},
    )
    sent = await router_answers._send(kas.router, claim, {}, on_write=lambda: effects.append("x"))
    assert sent is False and effects == []
