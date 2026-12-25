"""A Kiro Workflows run a teammate's turn started stops taking the chat's mode on a revoke.

The model of a teammate's turn in a session may start a run, which takes the chat's mode
as the owner's turn's run does (``RunOrigin.CHAT``). That holds only while every teammate
whose words the turn ran is still admitted: a revoke before the router first sees the
run makes it another's (``kas_step_mode._turn_works_for_another``), and a revoke after
it makes the run's next step wait for a person (``router_base.HeldOrigin``). The owner's
own turn is never asked.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from teammate_caller import TEAMMATE_SUBJECT, enable_teammates
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard.chat_runner import _kas_step_mode_reader, _kas_turn_channel_reader
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.kas_workflows import policy, wire
from kiro_crew.kas_workflows.router_base import HeldOrigin, RunOrigin
from kiro_crew.safety_override import reset_singleton
from kiro_crew.shared_crew import ssm_invites
from kiro_crew.testing.wait import async_wait_until

WHO = (TEAMMATE_SUBJECT,)
_INVITE = TEAMMATE_SUBJECT.partition(":")[2]

_RUN_START = {
    "workflowId": "w0",
    "parentSessionId": "acp-parent",
    "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
}


@pytest.fixture(autouse=True)
def _teammate_admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {_INVITE: {"secret_sha256": "x"}})


@pytest.fixture
def state():
    reset_singleton()
    yield DashboardState(
        sessions=MagicMock(), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    reset_singleton()


def _revoke() -> None:
    """What ``ssm_invites.revoke`` leaves in memory: the invite gone from the copy."""
    ssm_invites._cache.pop(_INVITE)  # type: ignore[union-attr]


def _turn(who: str) -> SimpleNamespace:
    """Chat ``chat-1`` under Trust, with *who*'s turn running in the chat's mode."""
    marks: dict[str, Any] = {
        "teammate": {"_turn_teammate_sent": True, "_turn_teammate_who": WHO},
        "owner": {"_turn_owner_sent": True},
        "owner-with-teammate-steer": {"_turn_owner_sent": True},
    }[who]
    contributors = () if who == "owner" else WHO
    return SimpleNamespace(
        key="chat-1",
        turn_running=True,
        running=True,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_mode_opener=True,
        _turn_user_sent=True,
        _turn_contributors=contributors,
        _trust=True,
        **marks,
    )


def _end_turn(slot: SimpleNamespace) -> None:
    """What the end of the chat's turn leaves on it (``queue_cycle._end_turn_tail``)."""
    slot.turn_running = slot.running = False
    slot._turn_mode_opener = slot._turn_owner_sent = slot._turn_teammate_sent = False
    slot._turn_teammate_who = slot._turn_contributors = ()


async def _gate_passes(_event, _key, **_kw):
    return policy.StepGate()


async def _no_name_refusal(_command):
    return None


def _router(state, slot):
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


async def _step_answer(router, rt: FakeRuntime, node_id: str = "a") -> str:
    """The answer step *node_id* of run ``w0`` gets for a shell call: an option id, or held."""
    sink = router.sink_for(rt)
    session = f"s-{node_id}"
    node = {"workflowId": "w0", "nodeId": node_id, "type": "step", "sessionId": session}
    sink.on_notification(wire.NOTIFY_NODE_START, node)
    asked = len(rt.responses) + 1
    sink.on_step_request(asked, session, PERM, _shell())
    await async_wait_until(lambda: router.approvals() or len(rt.responses) == asked)
    return "held" if router.approvals() else _sent(rt)[-1]


@pytest.mark.asyncio
async def test_a_run_started_after_the_teammate_was_revoked_takes_no_mode(state) -> None:
    slot = _turn("teammate")
    _revoke()
    assert _kas_turn_channel_reader(slot)() is RunOrigin.OUTSIDE
    router = _router(state, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt) == "held"


@pytest.mark.parametrize("who", ["teammate", "owner-with-teammate-steer"])
@pytest.mark.asyncio
async def test_a_revoke_while_the_run_goes_on_reaches_its_next_step(state, who) -> None:
    """The step before the revoke took the chat's Trust; the one after waits for a person."""
    slot = _turn(who)
    router = _router(state, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt, "a") == "yes"
    _revoke()
    assert await _step_answer(router, rt, "b") == "held"


@pytest.mark.asyncio
async def test_a_teammate_still_admitted_keeps_the_chats_mode_for_the_run(state) -> None:
    slot = _turn("teammate")
    assert isinstance(_kas_turn_channel_reader(slot)(), HeldOrigin)
    router = _router(state, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt, "a") == "yes"
    assert await _step_answer(router, rt, "b") == "yes"


@pytest.mark.asyncio
async def test_the_owners_run_is_never_asked(state) -> None:
    slot = _turn("owner")
    assert _kas_turn_channel_reader(slot)() is RunOrigin.CHAT
    router = _router(state, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    _revoke()
    assert await _step_answer(router, rt) == "yes"


def test_a_check_that_raises_makes_the_run_anothers(state) -> None:
    from kiro_crew.kas_workflows import router_gate

    router = make_router()
    router._run_origins["w0"] = RunOrigin.CHAT

    def _raises() -> bool:
        raise RuntimeError("unreadable")

    router._run_holds["w0"] = HeldOrigin(RunOrigin.CHAT, WHO, _raises)
    assert router_gate._run_origin(router, "w0") is RunOrigin.OUTSIDE
    # Who it rested on stays: a turn that reads its end runs their words.
    assert router_gate._run_senders(router, "w0") == WHO


@pytest.mark.parametrize(("who", "senders"), [("teammate", WHO), ("owner", ())])
@pytest.mark.asyncio
async def test_the_turn_that_reads_the_runs_end_runs_the_teammates_words(
    state, who, senders
) -> None:
    """So that turn asks again at each call whether they are still admitted."""
    slot = _turn(who)
    router = _router(state, slot)
    started: list[str] = []
    router.set_turn_starter(lambda _slot_key, message: started.append(message) or True)
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    end = {"workflowId": "w0", "status": "completed", "parentSessionId": "acp-parent"}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, end)
    await async_wait_until(lambda: started)
    assert router.observe_from_channel(started[0]) is RunOrigin.CHAT
    assert router.observe_senders(started[0]) == senders


@pytest.mark.asyncio
async def test_a_revoke_during_the_turn_that_reads_the_runs_end_reaches_its_next_call(
    tmp_path, monkeypatch
) -> None:
    from chat_runner_coverage_helpers import _async_iter, _complete, _drive, _runner_state, _slot
    from test_chat_runner_kas_observe import _kas_client

    from kiro_crew.acp.types import EVENT_TEXT_CHUNK
    from kiro_crew.dashboard.deny_override import contributors_admitted
    from kiro_crew.kas_workflows import router as router_mod
    from kiro_crew.providers.base import LLMEvent

    router = make_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    runner_state, client = _runner_state(tmp_path)
    runner_state.sessions.get_or_create.return_value = (client, False, False)
    _kas_client(client)
    seen: list[bool] = []

    def _observe(*_a, **_kw):
        seen.append(contributors_admitted(slot))
        _revoke()
        seen.append(contributors_admitted(slot))
        return _async_iter([LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"), _complete()])

    client.stream_observe = MagicMock(side_effect=_observe)
    slot = _slot()
    message = router.prepare_observe(
        slot.key, "investigate", "completed", "acp-parent", origin=RunOrigin.CHAT, senders=WHO
    )
    await _drive(runner_state, slot, message)
    assert seen == [True, False]


def test_a_busy_turn_that_reads_a_held_runs_end_takes_its_teammates(monkeypatch) -> None:
    """Kiro Agent folds the end into the owner's turn running then: a revoke reaches it."""
    from kiro_crew.dashboard.deny_override import contributors_admitted
    from kiro_crew.dashboard.handlers.kas_workflows import _mark_running_turn
    from kiro_crew.kas_workflows import router as router_mod

    router = make_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    message = router.prepare_observe(
        "chat-1", "investigate", "completed", "acp-parent", origin=RunOrigin.CHAT, senders=WHO
    )
    owners_turn = _turn("owner")
    _mark_running_turn(owners_turn, message)
    assert owners_turn._turn_contributors == WHO and contributors_admitted(owners_turn)
    _revoke()
    assert not contributors_admitted(owners_turn)


def test_a_revoke_rederives_the_stored_policy_sub_agents_inherit(tmp_path, monkeypatch) -> None:
    """A teammate's turn under the chat's own YOLO stores ``"auto"`` for its sub-agents;
    the revoke writes ``""``, which they read at their next request."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.shared_crew import routes_invites, routes_ssm

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    for name, value in vars(_turn("teammate")).items():
        if name not in ("key", "_trust", "turn_running", "running"):
            setattr(slot, name, value)
    slot.task = MagicMock(done=lambda: False)  # the teammate's turn runs
    key = effective_session_key(slot)
    monkeypatch.setattr(chat_yolo, "held", lambda session: session == key)
    monkeypatch.setattr(chat_yolo, "live", lambda session: session == key)
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(
        state.sessions, "set_approval_policy", lambda k, policy: written.append((k, policy))
    )
    routes_ssm.drop_revoked_grants({"state": state})  # type: ignore[arg-type]
    assert (key, "auto") in written
    written.clear()
    _revoke()
    routes_invites.drop_revoked_grants({"state": state})  # type: ignore[arg-type]
    assert (key, "") in written


def test_a_conductors_turn_a_revoked_teammate_steered_starts_another_s_run(state) -> None:
    """No person opened it, so it is no user's turn; the revoke still makes the run another's."""
    slot = _turn("owner")
    slot._turn_owner_sent = slot._turn_user_sent = False
    slot._turn_contributors = WHO
    assert isinstance(_kas_turn_channel_reader(slot)(), HeldOrigin)
    _revoke()
    assert _kas_turn_channel_reader(slot)() is RunOrigin.OUTSIDE


@pytest.mark.asyncio
async def test_a_channel_run_a_teammate_steered_waits_after_the_revoke(state) -> None:
    """A channel's run takes the chat's Trust; once its teammate is revoked, no more."""
    slot = _turn("owner")
    slot._turn_channel_origin = True
    slot._turn_contributors = WHO
    held = _kas_turn_channel_reader(slot)()
    assert isinstance(held, HeldOrigin) and held.origin is RunOrigin.CHANNEL
    router = _router(state, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert await _step_answer(router, rt, "a") == "yes"
    _revoke()
    assert await _step_answer(router, rt, "b") == "held"


# -- a sub-agent a teammate's turn started ------------------------------------


def _running_session(state, senders=WHO):
    slot = state.get_or_create_slot("chat-1")
    slot._turn_teammate_sent = True
    slot._turn_teammate_who = senders
    slot._turn_contributors = senders
    slot.task = MagicMock(done=lambda: False)
    return slot


def test_a_sub_agent_names_the_teammates_of_the_turn_that_spawned_it(tmp_path) -> None:
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import deny_override

    state = _make_state(tmp_path)
    _running_session(state)
    assert deny_override.spawned_child_senders(state, "dashboard:chat-1") == WHO
    with deny_override.spawn_mode(state, True, WHO):
        assert deny_override.SPAWN_SENDERS.get() == WHO
    with deny_override.spawn_mode(state, False, WHO):
        # A run that follows nothing still names them: a continuation of it runs their words.
        assert deny_override.SPAWN_SENDERS.get() == WHO
    nested = SimpleNamespace(
        id="r1",
        done=False,
        conversation_key="",
        started=1.0,
        _spawn_senders=WHO,
        _deny_follows_chat_mode=True,
    )
    state.subagents = SimpleNamespace(_agents={"r1": nested})
    assert deny_override.spawned_child_senders(state, "subagent:r1") == WHO
    assert deny_override.spawned_child_follows_chat_mode(state, "subagent:r1") is True
    _revoke()
    assert deny_override.spawned_child_follows_chat_mode(state, "subagent:r1") is False


def test_a_revoke_ends_the_mode_of_a_running_sub_agent_its_teammate_started(state) -> None:
    from kiro_crew.dashboard import answering_mode, deny_override
    from kiro_crew.subagent_manager.run import _revoked_unless_senders_admitted

    theirs = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=WHO, app="")
    owners = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=(), app="")
    revoked = _revoked_unless_senders_admitted(theirs, None)
    assert answering_mode.run_takes_mode(theirs, "dashboard:chat-1") is True
    assert revoked() is False
    _revoke()
    assert answering_mode.run_takes_mode(theirs, "dashboard:chat-1") is False
    assert revoked() is True, "its inherited auto ends at its next request"
    assert answering_mode.run_takes_mode(owners, "dashboard:chat-1") is True
    holder = SimpleNamespace(subagents=SimpleNamespace(_agents={"t": theirs, "o": owners}))
    deny_override.stop_revoked_runs_following(holder)
    assert theirs._deny_follows_chat_mode is False
    assert owners._deny_follows_chat_mode is True, "the owner's own runs are left alone"


def test_a_queued_sub_agent_keeps_the_teammates_it_was_spawned_for(tmp_path) -> None:
    from kiro_crew.dashboard import deny_override
    from kiro_crew.shared_crew.turn_sender import UNNAMED
    from kiro_crew.subagent_parts import admission_surface

    manager = type("M", (), {})()
    manager._agents = {}
    with deny_override.spawn_mode(None, True, WHO):
        admission_surface.carry_spawn_follows(manager, "q1", None)
    assert admission_surface._take_spawn_follows(manager, "q1", True) is True
    assert admission_surface._take_spawn_senders(manager, "q1", True, "", "") == WHO
    # Taken once: a second drain finds nothing kept, as after a restart, and no chat.
    assert admission_surface._take_spawn_senders(manager, "q1", True, "", "") == UNNAMED
