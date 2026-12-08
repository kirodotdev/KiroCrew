"""The turn that reads a workflow run's end inherits the run's origin.

When a run ends, Kiro Agent wakes the run's parent session with a model turn no
client sent, and the chat reads it as an observe turn. A run channel content
started keeps the ``gateway --approval yolo`` grant from its steps; its end's turn
is held to the same: neither that turn's own calls nor the steps of a run its
model starts take the grant. A run a dashboard turn started is unchanged.

Driven through a real ``_run_chat`` on the chat's slot task, with a scripted
provider (``chat_runner_coverage_helpers``) and the dashboard's own readers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_runner_coverage_helpers import (
    _answer_card,
    _async_iter,
    _complete,
    _permission,
    _quiet_sel,
    _runner_state,
    _settle,
    _slot,
)
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.server import _apply_startup_yolo
from kiro_crew.kas_workflows import policy
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.safety_override import reset_singleton
from kiro_crew.testing.wait import async_wait_until

PARENT = "acp-parent"


async def _gate_passes(_event, _key, **_kw):
    return policy.StepGate()


async def _no_name_refusal(_command):
    return None


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A chat on Kiro Agent in a gateway started as ``gateway --approval yolo``."""
    reset_singleton()
    state, client = _runner_state(tmp_path)
    cfg = SimpleNamespace(
        agent=SimpleNamespace(dangerously_skip_permissions=False, yolo_duration="6h")
    )
    with patch("kiro_crew.safety_override.sel"):
        _apply_startup_yolo(state, cfg, approval_mode="yolo")
    client.client = MagicMock(
        pop_pending_oauth_requests=MagicMock(return_value=[]),
        runtime=SimpleNamespace(acp_backend="kas", is_alive=lambda: True),
        session_id=PARENT,
    )
    state.sessions.get_or_create.return_value = (client, False, False)
    slot = _slot()
    state._slots[slot.key] = slot
    router = make_router(gate=_gate_passes, name_grant=_no_name_refusal, audit=lambda **_kw: None)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    name_chat_session(router, slot.key, PARENT)
    started: list[tuple[str, str]] = []
    router.set_turn_starter(lambda key, message: started.append((key, message)) or True)
    yield state, client, slot, router, started
    reset_singleton()


def _ended_run(router, slot, *, from_channel: bool) -> FakeRuntime:
    """Run ``w-old``, started by channel content or by a dashboard turn, ends."""
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    # The chat's turn that started the run, as its reader answers then.
    router.note_chat_session(
        slot.key,
        None,
        lambda _: ("normal", "normal"),
        identity=lambda: ("", "", f"dashboard:{slot.key}"),
        turn_channel=lambda: from_channel,
    )
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w-old", "workflowName": "deploy", "parentSessionId": PARENT},
    )
    sink.on_notification(
        wire.NOTIFY_RUN_COMPLETE,
        {
            "workflowId": "w-old",
            "status": "completed",
            "parentSessionId": PARENT,
            "finalState": {"status": "completed", "workflowName": "deploy"},
        },
    )
    return rt


async def _observe_turn(state, slot, client, message: str, observed) -> None:
    """The chat's observe turn for *message*, reading *observed* as Kiro Agent's turn."""
    client.stream_observe = MagicMock(side_effect=lambda *_a, **_kw: observed())
    client.stream = MagicMock(side_effect=lambda *_a, **_kw: _async_iter([_complete()]))
    client.stream_command = client.stream
    # A card the turn shows is refused, as a person would refuse it.
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
    slot._empty_response_retries = 2
    with _quiet_sel():
        # On the slot's task, as the observe starter runs it (enqueue_or_run_prompt).
        slot.task = asyncio.ensure_future(chat_runner._run_chat(state, slot, message))
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)


@pytest.mark.parametrize(("from_channel", "approved"), [(True, False), (False, True)])
@pytest.mark.asyncio
async def test_the_run_end_turns_own_call_takes_the_grant_only_for_a_dashboard_run(
    chat, from_channel, approved
):
    # Given: run w-old, started by channel content or by a dashboard turn, has ended
    state, client, slot, router, started = chat
    _ended_run(router, slot, from_channel=from_channel)
    await async_wait_until(lambda: started)
    [(key, message)] = started
    assert key == slot.key

    async def observed():
        yield _permission()
        yield _complete()

    # When: the chat's observe turn reads Kiro Agent's turn, which asks for a shell call
    await _observe_turn(state, slot, client, message, observed)
    # Then: the grant approves it only when a dashboard turn started the run
    if approved:
        client.approve_tool.assert_awaited_once_with("req-cov-1")
    else:
        client.approve_tool.assert_not_awaited()


@pytest.mark.parametrize(("from_channel", "expected"), [(True, "held"), (False, "yes")])
@pytest.mark.asyncio
async def test_a_run_the_run_end_turns_model_starts_inherits_the_origin(
    chat, from_channel, expected
):
    # Given: run w-old, started by channel content or by a dashboard turn, has ended
    state, client, slot, router, started = chat
    rt = _ended_run(router, slot, from_channel=from_channel)
    await async_wait_until(lambda: started)
    [(_key, message)] = started
    sink = router.sink_for(rt)

    async def observed():
        # The model of Kiro Agent's turn starts run w-new.
        sink.on_notification(
            wire.NOTIFY_RUN_START,
            {
                "workflowId": "w-new",
                "parentSessionId": PARENT,
                "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
            },
        )
        yield _complete()

    await _observe_turn(state, slot, client, message, observed)
    # When: a step of w-new asks for a shell call after the turn ended
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w-new", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    # Then: the grant approves it only when a dashboard turn started w-old
    assert (_sent(rt) or ["held"])[0] == expected
