"""The chat's agent and app reach its runs' steps as they are when a step asks.

A chat's turn (``dashboard/chat_turn/kas_workflow_turn.py``) and the launch route
(``dashboard/handlers/kas_workflows.py``) name the chat's Kiro Agent session to the
router with ``note_chat_session``. Its ``identity`` reader answers the chat's
``(agent, app)``, the pair the chat's turn passes the tool gate, read when the
step's request is judged: a chat moved to another agent or app after its turn is
judged as it is then.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from chat_runner_coverage_helpers import _complete, _drive, _runner_state, _set_stream, _slot
from kas_workflow_helpers import FakeRuntime, chat_resolves_as, make_router
from test_kas_workflows_parity_routes import _Chat, _kas_session, _launch
from test_kas_workflows_step_gate import PERM, _shell

import kiro_crew.dashboard.handlers.kas_workflows as kas_handlers
from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.kas_workflows import policy
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.wait import async_wait_until

#: The chat's agent and app after its turn: what its step must be judged under.
MOVED = ("crew-ops", "deploy-web")


@pytest.fixture
def judged(monkeypatch) -> SimpleNamespace:
    """The gateway's router, whose step gate records the chat pair it is handed."""
    seen: list[Any] = []

    async def _gate(_event, _key, **kwargs):
        seen.append(kwargs["chat"])
        return policy.StepGate()

    async def _no_refusal(_request, _operation, **_kw):
        return None

    router = make_router(gate=_gate, audit=lambda **_k: None)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_handlers, "_refusal", _no_refusal)
    monkeypatch.setattr(kas_handlers, "_audit_authorization", lambda *_a: None)
    return SimpleNamespace(router=router, seen=seen)


async def _a_step_asks(router, rt: FakeRuntime, workflow_id: str) -> None:
    """Step ``a`` of *workflow_id*, a run under the chat's session, asks to run a command."""
    sink = router.sink_for(rt)
    tree = [{"type": "step", "id": "a", "label": "Do"}]
    start = {"workflowId": workflow_id, "parentSessionId": "acp-parent", "nodeTree": tree}
    sink.on_notification(wire.NOTIFY_RUN_START, start)
    node = {"workflowId": workflow_id, "nodeId": "a", "type": "step", "sessionId": "s0"}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)


@pytest.mark.asyncio
async def test_a_step_is_judged_under_the_agent_and_app_its_chat_has_after_its_turn(
    tmp_path, judged, monkeypatch
):
    from kiro_crew.dashboard import chat_runner

    # Given: a chat on its Kiro Agent session, in no app, with Kiro Workflows on
    monkeypatch.setattr(chat_runner, "kas_workflows_enabled", lambda _cfg: True)
    state, client = _runner_state(tmp_path)
    state.sessions.get_or_create.return_value = (client, False, False)
    rt = FakeRuntime()
    client.client = SimpleNamespace(
        runtime=rt, session_id="acp-parent", pop_pending_oauth_requests=lambda: []
    )
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."), _complete()])
    slot = _slot("chat-1")

    # When: a turn of it runs, the chat then moves to another agent and an app, and
    # a step of a run under its session asks
    await _drive(state, slot)
    slot.agent, slot._app = MOVED
    await _a_step_asks(judged.router, rt, "w0")

    # Then: the step's gate is handed the chat's agent and app as they are now
    assert judged.seen == [MOVED]


@pytest.mark.asyncio
async def test_a_launched_runs_step_is_judged_under_the_agent_and_app_its_chat_has_then(
    tmp_path, judged, monkeypatch
):
    # Given: an open chat on crew-dev, in no app, on a live Kiro Agent session
    rt, sessions = _kas_session("w1")
    chat_resolves_as(monkeypatch, "crew-dev")
    chat = _Chat(str(tmp_path), agent="crew-dev")

    # When: a run is launched in it, the chat then moves to another agent and an app,
    # and a step of that run asks
    status, body = await _launch(chat, sessions)
    assert status == 200, body
    chat.agent, chat._app = MOVED
    await _a_step_asks(judged.router, rt, "w1")

    # Then: the step's gate is handed the chat's agent and app as they are now
    assert judged.seen == [MOVED]
