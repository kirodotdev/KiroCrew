"""A Kiro Agent run first seen during a Dashboard card's turn is stopped, and its steps refused.

A card's turn may not hand work to another session or job, and Kiro Agent asks no
permission for ``run_workflow``, so the router stops such a run when its first
notification arrives, while the card's turn still runs (``card_send.card_turn``),
refuses every request of its steps, and writes one row for its end that says why.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import FakeRuntime, listed_run, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard import card_send
from kiro_crew.dashboard.chat_runner import _kas_card_turn_reader
from kiro_crew.kas_workflows import mirror, policy, wire
from kiro_crew.kas_workflows.router_base import DashboardHooks
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

_RUN_START = {"workflowId": "w0", "parentSessionId": "acp-parent", "workflowName": "count-notes"}
_STEP_START = {
    "workflowId": "w0",
    "nodeId": "a",
    "type": "step",
    "sessionId": "s0",
    "parentSessionId": "acp-parent",
}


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


def _run_workflow_called(sink) -> None:
    """Chat-1's ``run_workflow`` call completing, as Kiro Agent reports it before ``run_start``."""
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-run",
        "status": "completed",
        "title": "Run Workflow",
        "rawInput": {"inputs": {}, "workflowPath": "/notes/count-notes.workflow.json"},
        "rawOutput": {"status": "running", "workflowId": "w0"},
    }
    sink.on_watched_notification("session/update", {"sessionId": "acp-parent", "update": update})


async def _step_asks(router, rt: FakeRuntime, sink) -> None:
    """Run w0's step starts and asks for a shell call; waits for its answer."""
    sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses and not router._tasks)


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


@pytest.mark.parametrize("called", [True, False], ids=["card-call", "person-run-resumed"])
async def test_a_run_a_runs_list_read_folded_in_before_its_run_start(called):
    # Given: a card's turn on chat-1, and run w0 in the mirror from a runs list read:
    # the card's run_workflow call started it, or it is a person's run Kiro Agent resumes
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1"):
        if called:
            _run_workflow_called(sink)
        listed_run(router, "w0", "running" if called else "paused")

        # When: its run_start arrives and its step asks
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        await _step_asks(router, rt, sink)

    # Then: only the card's run is stopped and its step refused
    assert (_cancels(rt), _sent(rt)) == (
        ([wire.METHOD_CANCEL], ["no"]) if called else ([], ["yes"])
    )


@pytest.mark.parametrize("card", [True, False], ids=["card-turn", "persons-turn"])
async def test_a_run_whose_run_start_is_read_after_its_turn_ended(card):
    # Given: chat-1's run_workflow call read during a card's turn, or during a person's
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1") if card else nullcontext():
        _run_workflow_called(sink)

    # When: the turn has ended when the run's run_start is read, and its step asks
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    await _step_asks(router, rt, sink)

    # Then: only the card's run is stopped and its step refused
    assert (_cancels(rt), _sent(rt)) == (([wire.METHOD_CANCEL], ["no"]) if card else ([], ["yes"]))


@pytest.mark.parametrize("card", [True, False], ids=["card-turn", "persons-turn"])
async def test_a_run_a_full_mirror_refused_at_its_run_start(card, monkeypatch):
    # Given: the mirror full of live runs (one, here) when chat-1's call starts run w0
    monkeypatch.setattr(mirror, "MAX_LIVE_RUNS", 1)
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    listed_run(router, "w-other", "running")
    with card_send.card_turn("dashboard:chat-1") if card else nullcontext():
        _run_workflow_called(sink)
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    assert "w0" not in router.mirror

    # When: the other run ends, so w0's next notification routes it, and its step asks
    done = {"workflowId": "w-other", "status": "completed", "finalState": {}}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)
    await _step_asks(router, rt, sink)

    # Then: only the card's run is stopped once routed, and its step refused
    assert (_cancels(rt), _sent(rt)) == (([wire.METHOD_CANCEL], ["no"]) if card else ([], ["yes"]))
