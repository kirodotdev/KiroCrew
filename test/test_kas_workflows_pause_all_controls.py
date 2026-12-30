"""Under Pause all, the run controls that start work answer what a launch into the chat answers.

Run again, Retry, Resume, "more passes", Mark done and a step reply start work in
the run's chat, so on a chat Pause all holds each answers 409 ``crew_paused`` with
main's sentence before anything reaches Kiro Agent, as a launch does. A person's
answer to a step's waiting permission request still goes through, as main lets an
answer to a held chat's own request through.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from kas_workflow_helpers import (
    LOOP_PLAN,
    driven,
    failed_state,
    loop_state,
    name_chat_session,
    parallel_state,
)
from test_kas_workflows_parity_routes import kas  # noqa: F401 -- the routes' fixture
from test_kas_workflows_parity_routes import _app_with
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew import crew_pause
from kiro_crew.dashboard import deny_override
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

_BASE = "/api/workflows/kas/runs/w1"


def _paused_state() -> dict:
    state = dict(parallel_state(), status="paused")
    state["root"] = dict(state["root"], status="paused")
    return state


def _park_a(router, rt) -> None:
    """Step ``a`` parked for the person's next message."""
    router.sink_for(rt).on_notification(
        wire.NOTIFY_NODE_PAUSED,
        {
            "workflowId": "w1",
            "nodeId": "a",
            "reason": "Step requested user input via send_message.",
            "attention": [{"kind": "question", "nodeId": "a", "sessionId": "sa"}],
        },
    )


_CONTROLS = {
    "run-again": (failed_state, None, "/restart", {}, None),
    "retry": (failed_state, None, "/retry", {}, None),
    "resume": (_paused_state, None, "/resume", {}, None),
    "more-passes": (loop_state, LOOP_PLAN, "/steps/loop/grant", {"iterations": 2}, None),
    "mark-done": (loop_state, LOOP_PLAN, "/steps/loop/complete", {"status": "completed"}, None),
    "step-reply": (parallel_state, None, "/steps/a/reply", {"text": "go on"}, _park_a),
}


@pytest.fixture
def paused_chat(kas, monkeypatch):  # noqa: F811 -- the routes' fixture
    """Chat ``chat-1``, open and held by Pause all; its session is run ``w1``'s parent."""
    name_chat_session(kas.router, "chat-1", "acp-parent")
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot.key == "chat-1")
    return _app_with({"chat-1": SimpleNamespace(key="chat-1", project="/tmp")})


@pytest.mark.parametrize("control", sorted(_CONTROLS))
async def test_under_pause_all_a_control_that_starts_work_is_refused_and_sends_nothing(
    kas, paused_chat, control  # noqa: F811 -- the routes' fixture
):
    # Given: a run of a chat Pause all holds, in the state the control acts on
    state, plan, path, body, setup = _CONTROLS[control]
    rt = driven(kas.router, state(), plan)
    if setup is not None:
        setup(kas.router, rt)
    await async_wait_until(lambda: not kas.router._tasks)  # the run's first read
    before = (list(rt.calls), list(rt.notifications))

    # When: the person presses the control
    async with TestClient(TestServer(paused_chat)) as client:
        resp = await client.post(_BASE + path, json=body)
        answer = await resp.json()

    # Then: the launch's paused answer, and nothing reached Kiro Agent
    assert (resp.status, answer) == (
        409,
        {"error": "This crew is paused. Resume it from the Board.", "code": "crew_paused"},
    )
    assert (rt.calls, rt.notifications) == before


@pytest.mark.parametrize("control", sorted(_CONTROLS))
async def test_pause_all_pressed_while_a_teammate_is_noted_still_holds_the_control(
    kas, monkeypatch, control  # noqa: F811 -- the routes' fixture
):
    """The note of a teammate saves the chat; the owner can press Pause all during that save."""
    # Given: a run in the state the control acts on, in a chat nothing holds yet
    state, plan, path, body, setup = _CONTROLS[control]
    name_chat_session(kas.router, "chat-1", "acp-parent")
    held: list[str] = []
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot.key in held)

    async def _saves(*_args) -> None:
        held.append("chat-1")

    monkeypatch.setattr(deny_override, "note_or_refusal", _saves)
    rt = driven(kas.router, state(), plan)
    if setup is not None:
        setup(kas.router, rt)
    await async_wait_until(lambda: not kas.router._tasks)
    before = (list(rt.calls), list(rt.notifications))

    # When: a teammate presses the control, and Pause all lands during the save
    app = _app_with({"chat-1": SimpleNamespace(key="chat-1", project="/tmp")})
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(_BASE + path, json=body)
        answer = await resp.json()

    # Then: the control answers as in a paused chat, and nothing reached Kiro Agent
    assert held and (resp.status, answer["code"]) == (409, "crew_paused")
    assert (rt.calls, rt.notifications) == before


async def test_under_pause_all_a_persons_answer_to_a_steps_request_goes_through(
    kas, paused_chat  # noqa: F811 -- the routes' fixture
):
    # Given: a step's permission request held for a person in a chat Pause all holds
    rt = driven(kas.router, parallel_state())
    kas.router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: ("normal", ""),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    kas.router._step_runtime["sa"] = kas.router._run_runtime["w1"]
    kas.router.sink_for(rt).on_step_request(1, "sa", PERM, {**_shell("ls"), "sessionId": "sa"})
    await async_wait_until(lambda: kas.router.approvals() and not kas.router._tasks)
    [held] = kas.router.approvals()

    # When: the person allows it
    async with TestClient(TestServer(paused_chat)) as client:
        resp = await client.post(
            f"/api/workflows/kas/approvals/{held['key']}", json={"optionId": "yes"}
        )

    # Then: the answer went to the step
    assert resp.status == 200 and _sent(rt) == ["yes"]
