"""With ``agent.kas_workflows`` off, the router answers no step's request and holds none.

A run started before the switch went off still asks for its steps. Each request is
refused unasked, whatever the chat's mode, and a question is declined with main's
no-person answer; one security log row names the switch. A request held before the
switch went off stays held until Stop.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import ChatProvider, driven, make_router, parallel_state, stop_step
from test_kas_workflows_router import _step_update, _turn_end
from test_kas_workflows_step_gate import PERM, _sent, _shell
from test_kas_workflows_step_user_input import _NO_PERSON, _RICH, UI

from kiro_crew.kas_workflows import policy
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.asyncio


def _run(switch, chat_mode, audits: list, **router_kwargs):
    """Run ``w1`` with step session ``sa``, its chat in *chat_mode* and the switch *switch*."""
    router = make_router(audit=lambda **kw: audits.append(kw), **router_kwargs)
    router._workflows_on = lambda: switch.on
    rt = driven(router, parallel_state())
    router.note_chat_session(
        "chat-1",
        ChatProvider(rt),
        mode=lambda _: (chat_mode.value, chat_mode.value),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    router._step_runtime["sa"] = router._run_runtime["w1"]
    return router, rt, router.sink_for(rt)


async def test_with_the_switch_off_a_step_is_refused_under_trust_and_a_held_one_stays():
    # Given: a step request held for a person while the switch was on, in a Normal chat
    switch, chat_mode, audits = SimpleNamespace(on=True), SimpleNamespace(value="normal"), []
    router, rt, sink = _run(switch, chat_mode, audits)
    sink.on_step_request(1, "sa", PERM, {**_shell("ls"), "sessionId": "sa"})
    await async_wait_until(lambda: router.approvals() and not router._tasks)

    # When: the switch goes off, the chat is put under Trust, and the step asks again
    switch.on, chat_mode.value = False, "trust"
    sink.on_step_request(2, "sa", PERM, {**_shell("pwd"), "sessionId": "sa"})
    await async_wait_until(lambda: rt.responses and not router._tasks)

    # Then: the new request is refused unasked, and the held one waits as it was
    assert _sent(rt) == ["no"]
    told = str(rt.responses[-1])
    assert "Kiro Workflows is turned off" in told and "safety policy" not in told
    assert [a["command"] for a in router.approvals()] == ["ls"]
    assert [(a["outcome"], a["metadata"]["reason"]) for a in audits] == [
        ("auto_rejected", "Kiro Workflows is turned off")
    ]


@pytest.mark.parametrize("mode", ["trust", "normal"])
async def test_a_request_inside_the_gate_when_the_switch_goes_off_is_refused(mode):
    # Given: a step request whose tool gate is still running, the switch on
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(_event, _key, **_kw):
        entered.set()
        await await_until(release, what="the gate's release")
        return policy.StepGate()

    async def no_name_refusal(_command):
        return None

    switch, chat_mode, audits = SimpleNamespace(on=True), SimpleNamespace(value=mode), []
    router, rt, sink = _run(switch, chat_mode, audits, gate=gate, name_grant=no_name_refusal)
    sink.on_step_request(1, "sa", PERM, {**_shell("ls"), "sessionId": "sa"})
    await await_until(entered, what="the step's tool gate")

    # When: the switch goes off before the gate returns
    switch.on = False
    release.set()
    await async_wait_until(lambda: (rt.responses or router.approvals()) and not router._tasks)

    # Then: refused unasked under either mode, nothing held, one row naming the switch
    assert _sent(rt) == ["no"] and router.approvals() == []
    assert [(a["outcome"], a["metadata"]["reason"]) for a in audits] == [
        ("auto_rejected", "Kiro Workflows is turned off")
    ]


@pytest.mark.parametrize("ended_by", ["stop", "turn_end"])
async def test_a_question_whose_step_ends_during_the_switch_read_is_not_held(ended_by):
    # Given: a step's question whose switch read is still in its thread
    entered, release = threading.Event(), threading.Event()

    def slow_on() -> bool:
        entered.set()
        assert release.wait(30), "the switch read was never released"
        return True

    switch, chat_mode, audits = SimpleNamespace(on=True), SimpleNamespace(value="normal"), []
    router, rt, sink = _run(switch, chat_mode, audits)
    router._workflows_on = slow_on
    sink.on_step_request(3, "sa", UI, _RICH)
    try:
        await async_wait_until(entered.is_set)
        # When: the step is stopped, or its turn ends, meanwhile
        if ended_by == "stop":
            await stop_step(router, "sa")
        else:
            sink.on_watched_notification("session/update", _step_update("sa", _turn_end()))
    finally:
        release.set()
    await async_wait_until(lambda: rt.responses and not router._tasks)

    # Then: the request was answered once, and no question waits for a person
    assert [rid for rid, _r in rt.responses] == [3] and router.questions() == []


async def test_the_gateways_router_reads_the_switch_through_its_default_reader(monkeypatch):
    # Given: the gateway's own router (get_router), and the switch off in the config
    from kiro_crew.kas_workflows import chat as kas_chat
    from kiro_crew.kas_workflows import router as router_mod

    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: False)
    router = router_mod.get_router()
    rt = driven(router, parallel_state())
    router.note_chat_session(
        "chat-1",
        ChatProvider(rt),
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    router._step_runtime["sa"] = router._run_runtime["w1"]

    # When: a step asks a question
    router.sink_for(rt).on_step_request(3, "sa", UI, _RICH)
    await async_wait_until(lambda: (rt.responses or router.questions()) and not router._tasks)

    # Then: main's no-person answer, and nothing held
    assert rt.responses == [(3, _NO_PERSON)] and router.questions() == []


async def test_with_the_switch_off_a_steps_question_is_declined_unasked():
    # Given: the switch off
    switch, chat_mode, audits = SimpleNamespace(on=False), SimpleNamespace(value="trust"), []
    router, rt, sink = _run(switch, chat_mode, audits)

    # When: a step asks a question
    sink.on_step_request(3, "sa", UI, _RICH)
    await async_wait_until(lambda: (rt.responses or router.questions()) and not router._tasks)

    # Then: main's no-person answer, nothing held, and one row naming the switch
    assert rt.responses == [(3, _NO_PERSON)] and router.questions() == []
    assert [(a["outcome"], a["metadata"]["reason"]) for a in audits] == [
        ("decline", "Kiro Workflows is turned off")
    ]
