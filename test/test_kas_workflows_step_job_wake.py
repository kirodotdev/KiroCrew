"""A run that a background job's wake turn starts gets no more Trust or YOLO than that turn had.

When a background job ends, Kiro Agent starts a turn on the chat, and that turn has
no Trust and no YOLO unless ``background_tasks.wake_follows_chat_mode`` lets it
follow the chat's mode (``tool_approval``). A run the turn's model starts keeps that
with the run, so its steps are judged as Normal: they ask before an irreversible
cloud command under YOLO too, Trust approves none of their calls, and turning YOLO
on leaves a held step waiting. These tests drive the chat turn's own wiring
(``_turn_kas_workflows``), which notes the chat before the turn's stream marks the
wake (``chat_runner._note_kas_wake``), and the frames of the chat's KAS session as the
reader loop reads them (``kas_background_jobs.observe_frame``), which may be before
that mark or after the turn's end.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from kas_workflow_helpers import ChatProvider, FakeRuntime, make_router, name_chat_session
from test_kas_workflows_card_turn_run import _run_workflow_begun, _run_workflow_called
from test_kas_workflows_step_gate import PERM, _no_name_refusal, _sent, _shell
from test_soft_confirm import _off

from kiro_crew.acp import kas_background_jobs
from kiro_crew.kas_workflows import router_gate, wire
from kiro_crew.security import soft_confirm
from kiro_crew.testing.wait import async_wait_until

_CLOUD = "gcloud compute instances delete vm-1"
_WRITE = "touch notes/out.txt"


async def _noted_chat(
    monkeypatch: pytest.MonkeyPatch,
    *,
    base: str = "normal",
    yolo: bool,
    others_wrote: bool = False,
    shared_crew: bool = False,
):
    """Chat-1 with a turn running, noted by the router as that turn notes it.

    The turn holds the Kiro Agent session ``acp-parent``, recorded as started with the
    workflow tools, which a turn on Kiro Agent needs to name its chat with the switch
    read off at admission. *base* is the chat's own mode (``normal`` or ``trust``), *yolo* a live YOLO that
    reaches the chat. Returns ``(router, slot, modes, note)``: setting
    ``modes["yolo"]`` turns YOLO on, and awaiting ``note(self_wake)`` notes the next
    turn.
    """
    from kiro_crew.dashboard.chat_runner import _turn_kas_workflows
    from kiro_crew.kas_workflows import chat as kas_chat
    from kiro_crew.kas_workflows import router as router_mod

    monkeypatch.setattr(kas_chat, "_ENABLED_CHATS", {})
    kas_chat.note_workflow_chat("dashboard:chat-1", "acp-parent")
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: shared_crew)
    router = make_router(audit=lambda **_kw: None, name_grant=_no_name_refusal)
    name_chat_session(router)
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    modes: dict[str, Any] = {"yolo": yolo}
    state = SimpleNamespace(
        is_yolo_active=lambda: modes["yolo"],
        yolo_reaches=lambda _slot, channel_origin: True,
    )
    slot = SimpleNamespace(
        key="chat-1",
        agent="",
        _app="",
        unattended=False,
        turn_running=True,
        _trust=base == "trust",
        _others_wrote=others_wrote,
        _wake_foreign_wrote=others_wrote,
        _turn_kas_wake_sid="",
    )
    cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend="kas", kas_workflows=False))

    async def note(self_wake: bool = False) -> None:
        turn = SimpleNamespace(
            client=ChatProvider(FakeRuntime()),
            is_new=False,
            message="",
            slot=slot,
            state=state,
            _kas_observe=False,
            _directive_self_wake=self_wake,
            session_key="dashboard:chat-1",
        )
        assert (
            await _turn_kas_workflows(turn, cfg, reconnect=False, observes_run_parent=False) is None
        )

    await note()
    return router, slot, modes, note


def _start_run(sink, order: str, workflow_id: str = "w0") -> None:
    """Chat-1's model starts *workflow_id*: its ``run_workflow`` call frames and its ``run_start``."""
    run_start = {"workflowId": workflow_id, "parentSessionId": "acp-parent", "nodeTree": []}
    if order == "call-frames-first":
        _run_workflow_begun(sink)
        _run_workflow_called(sink, workflow_id)
    sink.on_notification(wire.NOTIFY_RUN_START, run_start)
    if order == "run-start-first":
        _run_workflow_begun(sink)
        _run_workflow_called(sink, workflow_id)


def _start_step(sink, workflow_id: str = "w0", session_id: str = "s0") -> None:
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": workflow_id, "nodeId": "a", "type": "step", "sessionId": session_id},
    )


def _read(sink, update: dict[str, Any]) -> None:
    """A frame of chat-1's KAS session as the reader loop reads it: the router, then the job store."""
    params = {"sessionId": "acp-parent", "update": update}
    sink.on_watched_notification("session/update", params)
    frame = SimpleNamespace(method="session/update", params=params, id=None)
    kas_background_jobs.observe_frame("acp-parent", frame)


def _job_ended(sink) -> None:
    """Kiro Agent's notification that a job ended, then the wake turn it starts for it."""
    _read(
        sink,
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "[JOB NOTIFICATION] ..."},
            "_meta": {"kiro": {"notification": {"jobId": "job-1"}, "source": "steer"}},
        },
    )
    _read(sink, {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": "turn_start"}}})


def _turn_ended(sink) -> None:
    """Kiro Agent's ``turn_end`` for the turn it runs on chat-1's session."""
    _read(sink, {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": "turn_end"}}})


async def _run_of_turn(
    monkeypatch: pytest.MonkeyPatch,
    *,
    base: str,
    yolo: bool,
    wake: bool,
    others_wrote: bool = False,
    shared_crew: bool = False,
    order: str = "run-start-first",
):
    """Run w0, started by chat-1's turn, with step ``a`` started; the turn has ended.

    *wake* says the turn is a background job's wake, marked by the gateway's turn
    alone. Returns ``(router, runtime, sink, modes)``.
    """
    router, slot, modes, _note = await _noted_chat(
        monkeypatch, base=base, yolo=yolo, others_wrote=others_wrote, shared_crew=shared_crew
    )
    if wake:
        # Marked after the chat was noted, as the turn's stream marks it.
        slot._turn_kas_wake_sid = "acp-parent"
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    _start_run(sink, order)
    slot.turn_running = False
    slot._turn_kas_wake_sid = ""
    _start_step(sink)
    return router, rt, sink, modes


async def _step_asks(
    router, rt: FakeRuntime, sink, command: str, session_id: str = "s0", request_id: int = 1
) -> None:
    params = _shell(command)
    params["sessionId"] = session_id
    params["toolCall"]["toolCallId"] = f"tc-{request_id}"
    answered = len(rt.responses)
    held = len(router.approvals())
    sink.on_step_request(request_id, session_id, PERM, params)
    await async_wait_until(lambda: len(router.approvals()) > held or len(rt.responses) > answered)


@pytest.mark.parametrize("order", ["call-frames-first", "run-start-first"])
@pytest.mark.parametrize("why", ["others-wrote", "shared-crew"])
@pytest.mark.asyncio
async def test_under_yolo_a_run_a_narrowed_wake_turn_started_holds_its_cloud_command(
    monkeypatch, why, order
):
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under YOLO, a job's wake turn that had no YOLO, because other work
        # wrote in the chat or Shared Crew is on, started the run
        router, rt, sink, _ = await _run_of_turn(
            monkeypatch,
            base="normal",
            yolo=True,
            wake=True,
            others_wrote=why == "others-wrote",
            shared_crew=why == "shared-crew",
            order=order,
        )

        # When: a step of the run asks to run a cloud command that cannot be undone
        await _step_asks(router, rt, sink, _CLOUD)

    # Then: it waits for the person, as that turn's own call would
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.parametrize("order", ["call-frames-first", "run-start-first"])
@pytest.mark.asyncio
async def test_under_trust_a_step_write_of_a_run_a_narrowed_wake_turn_started_is_held(
    monkeypatch, order
):
    # Given: under Trust, a job's wake turn that had no Trust started the run
    router, rt, sink, _ = await _run_of_turn(
        monkeypatch, base="trust", yolo=False, wake=True, others_wrote=True, order=order
    )

    # When: a step of the run asks to write a file
    await _step_asks(router, rt, sink, _WRITE)

    # Then: it waits for the person, as a step under Normal does
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_turning_yolo_on_leaves_a_narrowed_wake_runs_cloud_command_waiting(monkeypatch):
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: a step of a run a narrowed job's wake turn started waits on its
        # irreversible cloud command, under Normal
        router, rt, sink, modes = await _run_of_turn(
            monkeypatch, base="normal", yolo=False, wake=True, others_wrote=True
        )
        await _step_asks(router, rt, sink, _CLOUD)
        assert _sent(rt) == [] and len(router.approvals()) == 1

        # When: the owner turns YOLO on
        modes["yolo"] = True
        answered = await router.recheck_pending({"chat-1"}, {"chat-1"})

    # Then: it keeps waiting for the person
    assert answered == 0 and _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.parametrize(
    "mode, command", [("yolo", _CLOUD), ("trust", _WRITE)], ids=["yolo-cloud", "trust-write"]
)
@pytest.mark.parametrize("turn", ["wake-follows-the-chat", "persons-turn"])
@pytest.mark.asyncio
async def test_a_run_a_following_wake_or_a_persons_turn_started_keeps_the_chats_mode(
    monkeypatch, turn, mode, command
):
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: a run started by a job's wake turn that follows the chat's mode (no
        # one else wrote, Shared Crew off), or by a person's turn in a chat others wrote in
        router, rt, sink, _ = await _run_of_turn(
            monkeypatch,
            base="trust" if mode == "trust" else "normal",
            yolo=mode == "yolo",
            wake=turn == "wake-follows-the-chat",
            others_wrote=turn == "persons-turn",
        )

        # When: a step asks
        await _step_asks(router, rt, sink, command)

    # Then: the chat's mode approves it, as on main
    assert _sent(rt) == ["yes"] and router.approvals() == []


@pytest.mark.parametrize("order", ["call-frames-first", "run-start-first"])
@pytest.mark.asyncio
async def test_under_yolo_a_run_started_before_the_gateway_marks_the_wake_holds_its_cloud_command(
    monkeypatch, order
):
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under YOLO, in a chat other work wrote in, a job ended and Kiro Agent
        # started its wake turn while the person's turn was still ending, so the
        # gateway has not marked the wake yet
        router, slot, _modes, _note = await _noted_chat(monkeypatch, yolo=True, others_wrote=True)
        rt = FakeRuntime()
        sink = router.sink_for(rt)
        _job_ended(sink)
        assert slot._turn_kas_wake_sid == ""

        # When: the wake turn's model starts a run, and a step of it asks to run a
        # cloud command that cannot be undone
        _start_run(sink, order)
        slot.turn_running = False
        _start_step(sink)
        await _step_asks(router, rt, sink, _CLOUD)

    # Then: it waits for the person, as the wake turn's own call would
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_a_wake_stays_recorded_after_a_stop_until_kiro_agents_turn_end(monkeypatch):
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under YOLO, in a chat other work wrote in, a job's wake turn was
        # stopped: the gateway's turn ended, Kiro Agent's turn goes on
        router, slot, _modes, _note = await _noted_chat(monkeypatch, yolo=True, others_wrote=True)
        rt = FakeRuntime()
        sink = router.sink_for(rt)
        _job_ended(sink)
        slot._turn_kas_wake_sid = "acp-parent"
        slot.turn_running = False

        # When: its model starts run w0, Kiro Agent then ends the turn, a person's
        # turn starts run w1, and a step of each asks to run a cloud command
        _start_run(sink, "call-frames-first", "w0")
        _turn_ended(sink)
        slot.turn_running = True
        slot._turn_kas_wake_sid = ""
        _start_run(sink, "call-frames-first", "w1")
        slot.turn_running = False
        _start_step(sink, "w0", "s0")
        _start_step(sink, "w1", "s1")
        await _step_asks(router, rt, sink, _CLOUD, "s0", 1)
        await _step_asks(router, rt, sink, _CLOUD, "s1", 2)

    # Then: w0's step waits for the person, and w1's runs under the chat's YOLO
    assert len(router.approvals("w0")) == 1 and router.approvals("w1") == []
    assert _sent(rt) == ["yes"]


@pytest.mark.asyncio
async def test_a_live_self_wake_run_and_a_live_narrowed_wake_run_keep_their_marks_past_the_bound(
    monkeypatch,
):
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    # Given: a monitor's self-wake turn started run w-self, and a job's wake turn with
    # no Trust or YOLO started run w-job; both still run
    router, slot, _modes, note = await _noted_chat(monkeypatch, yolo=False, others_wrote=True)
    sink = router.sink_for(FakeRuntime())
    await note(self_wake=True)
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w-self", "parentSessionId": "acp-parent", "nodeTree": []},
    )
    await note()
    slot._turn_kas_wake_sid = "acp-parent"
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w-job", "parentSessionId": "acp-parent", "nodeTree": []},
    )
    slot.turn_running = False
    slot._turn_kas_wake_sid = ""

    # When: as many later runs as the router routes are first seen, and end
    for n in range(MAX_ROUTED_RUNS):
        sink.on_notification(wire.NOTIFY_RUN_START, {"workflowId": f"later-{n}", "nodeTree": []})
        sink.on_notification(
            wire.NOTIFY_RUN_COMPLETE, {"workflowId": f"later-{n}", "status": "completed"}
        )

    # Then: both runs still read as their starting turns had them
    assert router_gate._run_start(router, "w-self").self_wake is True
    assert router_gate._run_start(router, "w-job").job_wake is True
