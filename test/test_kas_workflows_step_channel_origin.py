"""A workflow step takes the ``--approval yolo`` grant only for a run a dashboard turn started.

The grant is the dashboard's only (``DashboardState.yolo_reaches``): a turn a channel
message opened or steered keeps asking. A run outlives the turn whose model started
it, so the router keeps, for each run, whether channel content had reached that turn
when the run was first seen, and the chat's mode reader hands that to
``yolo_reaches`` when a step asks. A run the launch route started is the dashboard's;
a run the router holds no record for (one recovered after a gateway restart) counts
as one channel content started.

A YOLO armed in Settings reaches such a run's ordinary steps, and answers nothing that
holds one: no deny rule is passed for it. No mode of the chat, Trust included, answers any
step of a run a Dashboard card, an app or a teammate started or directs
(``RunOrigin.OUTSIDE``): each call waits for a person.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from kas_workflow_helpers import FakeRuntime, listed_run, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard import card_send, chat_yolo
from kiro_crew.dashboard.chat_runner import _kas_step_mode_reader, _kas_turn_channel_reader
from kiro_crew.dashboard.server import _apply_startup_yolo
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.kas_workflows import policy, wire
from kiro_crew.kas_workflows.router_base import KasWorkflowError, RunOrigin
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


def _chat(*, running: bool = True, opened: bool = False, steered: bool = False, **marks: Any):
    """Chat ``chat-1`` with a turn running or not, opened or steered by a channel message, or
    with the *marks* another's turn sets."""
    fields = {
        "key": "chat-1",
        "turn_running": running,
        "running": running,
        "_turn_channel_origin": opened,
        "_turn_channel_narrowed": steered,
        "_turn_mode_opener": not opened,
        **marks,
    }
    return SimpleNamespace(**fields)


#: What the running turn's open leaves on the chat for each one no mode answers for. A card's
#: turn is registered instead (:func:`_card_turn`).
_ANOTHERS_TURN: dict[str, dict[str, Any]] = {
    "card": {"_turn_mode_opener": False},
    "teammate": {"_turn_mode_opener": False, "_turn_user_sent": True},
    "app": {"_turn_mode_opener": False, "_turn_row": {"meta": {"turnActor": "app"}}},
    "steered-text": {"_turn_foreign_steered": True},
    "cards-job-wake": {
        "_turn_mode_opener": False,
        "_turn_job_wake": True,
        "_wake_card_wrote": True,
    },
}


def _card_turn(who: str) -> contextlib.AbstractContextManager[None]:
    return card_send.card_turn("dashboard:chat-1") if who == "card" else contextlib.nullcontext()


def _end_turn(slot: SimpleNamespace) -> None:
    """What the end of the chat's turn leaves on it (``queue_cycle._end_turn_tail``)."""
    slot.turn_running = slot.running = False
    slot._turn_channel_origin = False
    slot._turn_channel_narrowed = False
    slot._turn_mode_opener = False
    slot._turn_foreign_steered = slot._turn_job_wake = False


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
    asked = len(rt.responses) + 1
    sink.on_step_request(asked, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or len(rt.responses) == asked)
    return "held" if router.approvals() else _sent(rt)[-1]


@pytest.mark.parametrize(
    "turn, trusted, expected",
    [
        ({"opened": True}, False, "held"),
        ({"steered": True}, False, "held"),
        ({"running": False}, False, "held"),
        (_ANOTHERS_TURN["teammate"], False, "held"),
        ({}, False, "yes"),
        ({"opened": True}, True, "yes"),
    ],
    ids=[
        "channel-opened",
        "channel-steered",
        "no-turn",
        "teammate",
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


@pytest.fixture
def grant(monkeypatch):
    """A dashboard state, and how a mode is turned on in it: ``trust`` for the chat,
    ``yolo`` in Settings, ``chat_yolo`` for the chat alone."""
    reset_singleton()
    state = DashboardState(
        sessions=MagicMock(), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )

    def _on(slot: SimpleNamespace, mode: str) -> DashboardState:
        slot._trust = mode == "trust"
        if mode == "yolo":
            with patch("kiro_crew.safety_override.sel"):
                state.enable_yolo()
        if mode == "chat_yolo":
            monkeypatch.setattr(chat_yolo, "any_live", lambda: True)
            monkeypatch.setattr(chat_yolo, "live", lambda session: session == "dashboard:chat-1")
        return state

    yield _on
    reset_singleton()


@pytest.mark.parametrize("mode", ["trust", "yolo"])
@pytest.mark.parametrize("who", list(_ANOTHERS_TURN))
@pytest.mark.asyncio
async def test_no_mode_answers_an_ordinary_step_of_a_run_anothers_turn_started(grant, mode, who):
    """Nor does turning the mode on again answer the card that step waits on."""
    slot = _chat(**_ANOTHERS_TURN[who])
    router = _router(grant(slot, mode), slot)
    rt = FakeRuntime()
    with _card_turn(who):
        router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt) == "held"
    assert await router.recheck_pending(["chat-1"]) == 0 and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_a_listed_senders_run_takes_the_grants_its_turn_takes(grant):
    slot = _chat(_turn_mode_opener=False)
    router = _router(grant(slot, "trust"), slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt) == "yes"


@pytest.mark.asyncio
async def test_an_apps_own_chat_keeps_its_grants_for_its_runs(cli_yolo):
    slot = _chat(**_ANOTHERS_TURN["app"], _app="made-up-app")
    router = _router(cli_yolo, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt) == "yes"


@pytest.mark.parametrize("starter", ["dashboard", "channel"])
@pytest.mark.parametrize("meanwhile", ["channel", *_ANOTHERS_TURN])
@pytest.mark.asyncio
async def test_the_turn_that_runs_when_a_step_asks_changes_nothing(grant, starter, meanwhile):
    """The chat's own YOLO answers the run its own turn started, and no channel's."""
    slot = _chat(opened=starter == "channel")
    router = _router(grant(slot, "chat_yolo"), slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    marks = {"_turn_channel_origin": True} if meanwhile == "channel" else _ANOTHERS_TURN[meanwhile]
    vars(slot).update(turn_running=True, running=True, **marks)
    with _card_turn(meanwhile):
        assert await _step_answer(router, rt) == ("yes" if starter == "dashboard" else "held")


@pytest.mark.parametrize("trusted", [False, True], ids=["cli-grant", "trust"])
@pytest.mark.parametrize(("owners", "expected"), [(True, "yes"), (False, "held")])
@pytest.mark.asyncio
async def test_a_run_the_launch_route_started_takes_the_grant_whatever_turn_runs(
    cli_yolo, tmp_path, owners, expected, trusted
):
    """The owner's launch does. A Shared Crew teammate's takes no mode of the owner's chat."""
    slot = _chat(opened=True)  # a channel message's turn runs beside the person's launch
    slot._trust = trusted
    router = _router(cli_yolo, slot)
    rt = FakeRuntime()
    rt.answers[wire.METHOD_NEW] = {"workflowId": "w0", "initialState": {"status": "running"}}
    launch = router.launch_request(str(tmp_path), "bundled://investigate", {})
    await router.start_in_session(rt, "acp-parent", launch, owners=owners)
    _end_turn(slot)
    assert await _step_answer(router, rt) == expected


@pytest.mark.parametrize("owners", [True, False], ids=["owner", "teammate"])
@pytest.mark.asyncio
async def test_a_teammate_who_resumes_a_run_takes_it_out_of_the_chats_mode(grant, owners):
    """And out of reach of an "Always" given in one of its steps before. A request the
    router refuses changes nothing."""
    slot = _chat()
    router = _router(grant(slot, "trust"), slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt) == "yes"
    router._record_step_grant("s0", "cmd:ls")
    with pytest.raises(KasWorkflowError):
        await router.restart("w0", owners=False)  # it still runs
    assert await _step_answer(router, rt) == "yes"

    await router.control("w0", "resume", owners=owners)
    slot._trust = owners  # only an "Always" could answer the teammate's now
    assert await _step_answer(router, rt) == ("yes" if owners else "held")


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
    assert long_id not in router._run_origins


@pytest.mark.asyncio
async def test_a_run_recovered_with_no_record_of_its_start_keeps_asking(cli_yolo):
    slot = _chat()  # a dashboard turn runs, the reconnect that resumes the run
    router = _router(cli_yolo, slot)
    listed_run(router, "w0", "running")  # folded in from Kiro Agent's list, as recovery does
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    assert await _step_answer(router, rt) == "held"


@pytest.mark.parametrize("origin", [RunOrigin.CHAT, RunOrigin.CHANNEL])
@pytest.mark.asyncio
async def test_yolo_passes_a_deny_rule_only_on_a_step_of_a_run_the_dashboard_started(
    monkeypatch, origin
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
        turn_channel=lambda: origin,
    )
    sink = router.sink_for(rt := FakeRuntime())
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    node = {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    for rid, command in enumerate(("chmod 777 ./b", "ls"), start=1):
        sink.on_step_request(rid, "s0", PERM, _shell(command))
        await async_wait_until(lambda: len(rt.responses) == rid)

    # The ordinary step runs either way; the denied one only for the dashboard's run.
    assert _sent(rt) == ["no" if origin else "yes", "yes"]
