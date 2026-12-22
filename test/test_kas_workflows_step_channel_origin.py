"""A workflow step takes the ``--approval yolo`` grant only for a run a dashboard turn started.

The grant is the dashboard's only (``DashboardState.yolo_reaches``): a turn a channel
message opened or steered keeps asking. A run outlives the turn whose model started
it, so the router keeps, for each run, whether channel content had reached that turn
when the run was first seen, and the chat's mode reader hands that to
``yolo_reaches`` when a step asks. A run the launch route started is the dashboard's;
a run the router holds no record for (one recovered after a gateway restart) counts
as one channel content started.

A YOLO armed in Settings reaches such a run's ordinary steps, and answers nothing that
holds one: no deny rule is passed for it.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from kas_workflow_helpers import FakeRuntime, listed_run, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard.chat_runner import _kas_step_mode_reader, _kas_turn_channel_reader
from kiro_crew.dashboard.server import _apply_startup_yolo
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.kas_workflows import policy, wire
from kiro_crew.safety_override import reset_singleton
from kiro_crew.testing.wait import async_wait_until

_RUN_START = {
    "workflowId": "w0",
    "parentSessionId": "acp-parent",
    "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
}


@pytest.fixture
def cli_yolo():
    """A dashboard state started the way ``gateway --approval yolo`` starts one."""
    reset_singleton()
    state = DashboardState(
        sessions=MagicMock(), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    cfg = SimpleNamespace(
        agent=SimpleNamespace(dangerously_skip_permissions=False, yolo_duration="6h")
    )
    with patch("kiro_crew.safety_override.sel"):
        _apply_startup_yolo(state, cfg, approval_mode="yolo")
    yield state
    reset_singleton()


def _chat(
    *, running: bool = True, opened: bool = False, steered: bool = False, outside: bool = False
):
    """Chat ``chat-1`` with a turn running or not, opened or steered by a channel message, or
    opened by text the owner's crew did not write (*outside*: a card's, an app's)."""
    return SimpleNamespace(
        key="chat-1",
        turn_running=running,
        _turn_channel_origin=opened,
        _turn_channel_narrowed=steered,
        _turn_mode_opener=not (opened or outside),
    )


def _end_turn(slot: SimpleNamespace) -> None:
    """What the end of the chat's turn leaves on it (``queue_cycle._end_turn_tail``)."""
    slot.turn_running = False
    slot._turn_channel_origin = False
    slot._turn_channel_narrowed = False
    slot._turn_mode_opener = False


async def _gate_passes(_event, _key, **_kw):
    return policy.StepGate()


async def _no_name_refusal(_command):
    return None


def _router(state, slot):
    """A router whose chat ``chat-1`` was named by a turn, with the dashboard's own readers."""
    router = make_router(gate=_gate_passes, name_grant=_no_name_refusal, audit=lambda **_kw: None)
    name_chat_session(router)
    router.note_chat_session(
        "chat-1",
        None,
        _kas_step_mode_reader(state, slot),
        identity=lambda: ("", "", "dashboard:chat-1"),
        turn_channel=_kas_turn_channel_reader(slot),
    )
    return router


async def _step_answer(router, rt: FakeRuntime) -> str:
    """The answer step ``a`` of run ``w0`` gets for a shell call: an option id, or held."""
    sink = router.sink_for(rt)
    node = {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    return (_sent(rt) or ["held"])[0]


@pytest.mark.parametrize(
    "turn, trusted, expected",
    [
        ({"opened": True}, False, "held"),
        ({"steered": True}, False, "held"),
        ({"running": False}, False, "held"),
        ({"outside": True}, False, "held"),
        ({}, False, "yes"),
        ({"opened": True}, True, "yes"),
    ],
    ids=[
        "channel-opened",
        "channel-steered",
        "no-turn",
        "outside-text",
        "dashboard",
        "channel-under-trust",
    ],
)
@pytest.mark.asyncio
async def test_a_step_takes_the_cli_grant_only_when_a_dashboard_turn_started_its_run(
    cli_yolo, turn, trusted, expected
):
    slot = _chat(**turn)
    slot._trust = trusted  # the chat's own Trust is not the CLI grant
    router = _router(cli_yolo, slot)
    rt = FakeRuntime()
    # The model starts the run inside the turn: Kiro Agent's run_start comes meanwhile.
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt) == expected


@pytest.mark.parametrize(("owners", "expected"), [(True, "yes"), (False, "held")])
@pytest.mark.asyncio
async def test_a_run_the_launch_route_started_takes_the_grant_whatever_turn_runs(
    cli_yolo, tmp_path, owners, expected
):
    """The owner's launch does. A Shared Crew teammate's takes no mode of the owner's chat."""
    slot = _chat(opened=True)  # a channel message's turn runs beside the person's launch
    router = _router(cli_yolo, slot)
    rt = FakeRuntime()
    rt.answers[wire.METHOD_NEW] = {"workflowId": "w0", "initialState": {"status": "running"}}
    launch = router.launch_request(str(tmp_path), "bundled://investigate", {})
    await router.start_in_session(rt, "acp-parent", launch, owners=owners)
    _end_turn(slot)
    assert await _step_answer(router, rt) == expected


def test_a_run_named_by_an_id_over_the_cap_gets_no_origin_kept(cli_yolo):
    from kiro_crew.kas_workflows.mirror import MAX_RUN_ID_CHARS

    # Given: a chat whose dashboard turn runs, and a run named by an id longer than
    # the mirror holds
    router = _router(cli_yolo, _chat())
    long_id = "w" * (MAX_RUN_ID_CHARS + 1)

    # When: Kiro Agent sends that run's start
    sink = router.sink_for(FakeRuntime())
    sink.on_notification(wire.NOTIFY_RUN_START, {**_RUN_START, "workflowId": long_id})

    # Then: the router keeps no origin for it, as the mirror keeps no row for it
    assert long_id not in router.mirror
    assert long_id not in router._run_from_channel


@pytest.mark.asyncio
async def test_a_run_recovered_with_no_record_of_its_start_keeps_asking(cli_yolo):
    slot = _chat()  # a dashboard turn runs, the reconnect that resumes the run
    router = _router(cli_yolo, slot)
    listed_run(router, "w0", "running")  # folded in from Kiro Agent's list, as recovery does
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    assert await _step_answer(router, rt) == "held"


@pytest.mark.parametrize("from_channel", [False, True], ids=["dashboard", "channel"])
@pytest.mark.asyncio
async def test_yolo_passes_a_deny_rule_only_on_a_step_of_a_run_the_dashboard_started(
    monkeypatch, from_channel
):
    """The chat's own turn that reads such a run's end gets no override answer either."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.answering_mode._rules_on", lambda _passes: frozenset({"chmod-777"})
    )

    def _screen(command, waived=frozenset()):
        refused = command.startswith("chmod 777") and "chmod-777" not in waived
        return "deny rule chmod-777" if refused else None

    router = make_router(
        gate=_gate_passes,
        name_grant=_no_name_refusal,
        audit=lambda **_kw: None,
        screen=_screen,
        input_screen=lambda _event, _params, waived=frozenset(): None,
    )
    name_chat_session(router)
    router.note_chat_session(
        "chat-1",
        None,
        lambda _from_channel: ("trust", "yolo"),
        identity=lambda: ("", "", "dashboard:chat-1"),
        turn_channel=lambda: from_channel,
    )
    sink = router.sink_for(rt := FakeRuntime())
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    node = {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    for rid, command in enumerate(("chmod 777 ./b", "ls"), start=1):
        sink.on_step_request(rid, "s0", PERM, _shell(command))
        await async_wait_until(lambda: len(rt.responses) == rid)

    # The ordinary step runs either way; the denied one only for the dashboard's run.
    assert _sent(rt) == ["no" if from_channel else "yes", "yes"]
