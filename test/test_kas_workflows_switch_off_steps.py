"""With ``agent.kas_workflows`` off, the router answers no step's request and holds none.

A run started before the switch went off still asks for its steps. Each request is
refused unasked, whatever the chat's mode, and a question is declined with main's
no-person answer; one security log row names the switch. A request held before the
switch went off stays held until Stop.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from kas_workflow_helpers import ChatProvider, driven, make_router, parallel_state
from test_kas_workflows_step_gate import PERM, _sent, _shell
from test_kas_workflows_step_user_input import _NO_PERSON, _RICH, UI

from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio


def _run(switch, chat_mode, audits: list):
    """Run ``w1`` with step session ``sa``, its chat in *chat_mode* and the switch *switch*."""
    router = make_router(audit=lambda **kw: audits.append(kw))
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
    assert [a["command"] for a in router.approvals()] == ["ls"]
    assert [(a["outcome"], a["metadata"]["reason"]) for a in audits] == [
        ("auto_rejected", "Kiro Workflows is turned off")
    ]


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
