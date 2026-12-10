"""A Kiro Agent run first seen during a Dashboard card's turn is stopped, and its steps refused.

A card's turn may not hand work to another session or job, and Kiro Agent asks no
permission for ``run_workflow``, so the router stops such a run when its first
notification arrives, while the card's turn still runs (``card_send.card_turn``),
refuses every request of its steps, and writes one row for its end that says why.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard import card_send
from kiro_crew.dashboard.chat_runner import _kas_card_turn_reader
from kiro_crew.kas_workflows import policy, wire
from kiro_crew.kas_workflows.router_base import DashboardHooks
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

_RUN_START = {"workflowId": "w0", "parentSessionId": "acp-parent", "workflowName": "count-notes"}
_STEP_START = {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"}


async def _gate_passes(_event, _key, **_kw):
    return policy.StepGate()


async def _no_name_refusal(_command):
    return None


def _router(rows: list):
    """Chat ``chat-1`` under Trust, named by a turn with the dashboard's card reader."""
    router = make_router(gate=_gate_passes, name_grant=_no_name_refusal, audit=lambda **_kw: None)
    name_chat_session(router)
    router.note_chat_session(
        "chat-1",
        None,
        lambda _from_channel: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
        card_turn=_kas_card_turn_reader(SimpleNamespace(key="chat-1", linked_session_key="")),
    )
    router.set_dashboard_hooks(
        DashboardHooks(append_marker=lambda _s, content, meta: bool(rows.append((content, meta))))
    )
    return router


def _cancels(rt: FakeRuntime) -> list[str]:
    return [m for m, _p in rt.calls if m == wire.METHOD_CANCEL]


async def test_a_run_a_card_turn_starts_is_stopped_its_step_refused_and_one_row_says_why():
    # Given: chat-1 under Trust, with a Dashboard card's turn running on it
    rows: list = []
    router = _router(rows)
    rt = FakeRuntime()
    sink = router.sink_for(rt)

    # When: the turn's model starts a run, and its step asks before the stop lands
    with card_send.card_turn("dashboard:chat-1"):
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
        sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses and _cancels(rt))
    done = {"workflowId": "w0", "status": "aborted", "finalState": {}}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)

    # Then: the run was stopped once, the step's request refused unasked, and the end
    # wrote one row naming the card's turn
    assert _cancels(rt) == [wire.METHOD_CANCEL]
    assert _sent(rt) == ["no"] and router.approvals() == []
    [(content, meta)] = rows
    assert content == (
        "Workflow count-notes was stopped: a turn started by a Dashboard card cannot start "
        "a workflow."
    )
    assert meta["kas_event"]["type"] == "card_turn_stopped"


async def test_a_run_a_persons_turn_starts_in_the_same_chat_runs():
    # Given: the same chat, with a person's turn running on it
    rows: list = []
    router = _router(rows)
    rt = FakeRuntime()
    sink = router.sink_for(rt)

    # When: the turn's model starts a run, and its step asks
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses)

    # Then: nothing stopped it, and the chat's Trust approved its step
    assert _cancels(rt) == [] and _sent(rt) == ["yes"] and rows == []
