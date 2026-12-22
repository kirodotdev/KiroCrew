"""A call only a person may approve waits for one on a workflow step too.

The chat turn asks ``person_ask.needs_person`` before any rung approves a call: an
organization's ``ask`` on a Kiro Agent web term, or the first use of the AWS access
tool for an account and role. The step gate asks the same module, so under Trust
either waits for a person.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from test_kas_workflows_step_gate import _OPTIONS, _ask_framed, _real_identity_router, _sent

from kiro_crew.testing.wait import async_wait_until

_AWS_FRAME = {
    "sessionUpdate": "tool_call",
    "toolCallId": "tc-aws",
    "title": "aws_access",
    "kind": "other",
    "status": "in_progress",
    "rawInput": {"profile": "dev", "task": "list the buckets"},
    "_meta": {"kiro": {"mcpServerName": "kirocrew-core", "toolName": "aws_access"}},
}
_AWS_REQ = {
    "sessionId": "s0",
    "toolCall": {
        "toolCallId": "tc-aws",
        "status": "pending",
        "title": "@kirocrew-core/aws_access",
    },
    "options": list(_OPTIONS),
    "_meta": {
        "kiro": {
            "toolId": "mcp_kirocrew_core_aws_access",
            "consent": {"capability": "mcp", "resource": "kirocrew-core/aws_access"},
        }
    },
}


async def _cloud_step(reason: str, *, unattended: bool = False):
    """A trusted step's irreversible cloud command, the chat's Trust coming from *reason*,
    in a chat whose unattended reader says *unattended*."""
    from test_kas_workflows_step_gate import PERM, _no_name_refusal, _router, _shell

    router, rt, sink, _mode, _ = await _router("trust", name_grant=_no_name_refusal)
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: ("trust", reason),
        identity=lambda: ("", "", "dashboard:chat-1"),
        unattended=lambda: unattended,
    )
    # Not an aws command: the AWS access hold would hold its first use whatever the mode.
    sink.on_step_request(1, "s0", PERM, _shell("gcloud compute instances delete vm-1"))
    await async_wait_until(lambda: router.approvals() or rt.responses)
    return router, rt


@pytest.mark.asyncio
async def test_an_irreversible_cloud_command_holds_a_trusted_step_for_a_person():
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    # Given: the chat's owner-set Trust, and soft confirm on for the command's row
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # When: a step asks to run a command that cannot be undone
        router, rt = await _cloud_step("trust")

    # Then: no Trust sweep approves it; it waits for the person, as the chat's turn asks
    assert _sent(rt) == [] and len(router.approvals()) == 1
    assert await router.recheck_pending({"chat-1"}) == 0
    assert _sent(rt) == []


@pytest.mark.asyncio
async def test_under_yolo_an_irreversible_cloud_command_runs_as_before():
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    # Given: a live YOLO reaching the chat, under which the chat's own turn does not ask
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # When: a step asks to run a command that cannot be undone
        router, rt = await _cloud_step("yolo")

    # Then: it is approved, as on main
    assert _sent(rt) == ["yes"] and router.approvals() == []


@pytest.mark.asyncio
async def test_in_an_apps_unattended_chat_an_irreversible_cloud_command_runs_under_trust():
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    # Given: an app's chat no person has opened, under the app's Trust; its own turn
    # runs such a command with an audit row and asks nobody
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # When: a step asks to run a command that cannot be undone
        router, rt = await _cloud_step("scoped", unattended=True)

    # Then: it is approved under Trust, as on main, and no person is waited for
    assert _sent(rt) == ["yes"] and router.approvals() == []


@pytest.mark.parametrize("order", ["call-frames-first", "run-start-first"])
@pytest.mark.asyncio
async def test_a_run_a_monitors_self_wake_started_runs_an_irreversible_cloud_command_under_trust(
    order,
):
    from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
    from test_kas_workflows_card_turn_run import _run_workflow_begun, _run_workflow_called
    from test_kas_workflows_step_gate import PERM, _no_name_refusal, _shell
    from test_soft_confirm import _off

    from kiro_crew.kas_workflows import wire
    from kiro_crew.security import soft_confirm

    # Given: a chat under Trust whose running turn is a monitor's self-wake; that turn
    # runs such a command with an audit row and asks nobody. Its model's run_workflow
    # call frames are read before the run's run_start, as Kiro Agent sends them, or
    # the run_start is read first
    router = make_router(audit=lambda **_kw: None, name_grant=_no_name_refusal)
    name_chat_session(router)
    self_wake = [True]
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
        turn_self_wake=lambda: self_wake[0],
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    run_start = {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": []}
    if order == "call-frames-first":
        _run_workflow_begun(sink)
        _run_workflow_called(sink)
    sink.on_notification(wire.NOTIFY_RUN_START, run_start)
    if order == "run-start-first":
        _run_workflow_begun(sink)
        _run_workflow_called(sink)
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    # The self-wake turn has ended by the time the step asks.
    self_wake[0] = False

    # When: a step of that run asks to run a command that cannot be undone
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        sink.on_step_request(1, "s0", PERM, _shell("gcloud compute instances delete vm-1"))
        await async_wait_until(lambda: router.approvals() or rt.responses)

    # Then: it is approved under Trust, as the turn that started the run would have it
    assert _sent(rt) == ["yes"] and router.approvals() == []


async def _held_cloud_step(
    base: str, *, from_channel: bool = False, options: list[dict[str, str]] | None = None
):
    """A step's irreversible cloud command, held for the person under *base* (``normal``
    or ``trust``), in a run channel content started (*from_channel*) or not, its
    request offering *options* (the step gate's own by default).

    Returns ``(router, runtime, modes)``: setting ``modes["yolo"]`` turns YOLO on, which
    reaches the run unless channel content started it (``yolo_reaches``); setting
    ``modes["base"]`` changes the chat's own mode.
    """
    from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
    from test_kas_workflows_step_gate import PERM, _no_name_refusal, _shell

    from kiro_crew.kas_workflows import wire

    router = make_router(audit=lambda **_kw: None, name_grant=_no_name_refusal)
    name_chat_session(router)
    modes: dict[str, Any] = {"base": base, "yolo": False}

    def mode(channel: bool) -> tuple[str, str]:
        if modes["yolo"] and not channel:
            return "trust", "yolo"
        return modes["base"], "" if modes["base"] == "normal" else modes["base"]

    router.note_chat_session(
        "chat-1",
        None,
        mode=mode,
        identity=lambda: ("", "", "dashboard:chat-1"),
        turn_channel=lambda: from_channel,
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": []},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    params = _shell("gcloud compute instances delete vm-1")
    if options is not None:
        params["options"] = options
    sink.on_step_request(1, "s0", PERM, params)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    return router, rt, modes


@pytest.mark.parametrize("base", ["normal", "trust"])
@pytest.mark.asyncio
async def test_turning_yolo_on_runs_a_step_held_only_by_its_irreversible_cloud_command(base):
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under Normal or Trust, a step's irreversible cloud command waits for
        # the person, and nothing else holds it
        router, rt, modes = await _held_cloud_step(base)
        assert _sent(rt) == [] and len(router.approvals()) == 1

        # When: the owner turns YOLO on, which reaches the run
        modes["yolo"] = True
        answered = await router.recheck_pending({"chat-1"}, {"chat-1"})

    # Then: it goes ahead, as a live YOLO would have run it without asking
    assert answered == 1 and _sent(rt) == ["yes"] and router.approvals() == []


@pytest.mark.parametrize("second_hold", ["held-phrase", "bot-limit"])
@pytest.mark.asyncio
async def test_turning_yolo_on_leaves_a_cloud_command_another_hold_covers_waiting(
    monkeypatch, second_hold
):
    from test_soft_confirm import _off

    from kiro_crew import mate_held_rules, web_ask_rule
    from kiro_crew.security import soft_confirm

    # Given: a step's irreversible cloud command that a second hold covers too: an
    # organization's ask, or a moved Bot's held limit
    if second_hold == "held-phrase":
        monkeypatch.setattr(
            web_ask_rule, "held_phrases", lambda _e: ["the organization's policy asks"]
        )
    else:
        monkeypatch.setattr(
            mate_held_rules, "held_for", lambda *_a, **_kw: ["ask before any shell"]
        )
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        router, rt, modes = await _held_cloud_step("normal")
        assert _sent(rt) == [] and len(router.approvals()) == 1

        # When: the owner turns YOLO on
        modes["yolo"] = True
        answered = await router.recheck_pending({"chat-1"}, {"chat-1"})

    # Then: it keeps waiting for the person
    assert answered == 0 and _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_turning_yolo_on_leaves_a_channel_started_runs_cloud_command_waiting():
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: a run channel content started, whose step's cloud command waits
        router, rt, modes = await _held_cloud_step("normal", from_channel=True)
        assert _sent(rt) == [] and len(router.approvals()) == 1

        # When: the owner turns YOLO on, which does not reach such a run
        modes["yolo"] = True
        answered = await router.recheck_pending({"chat-1"}, {"chat-1"})

    # Then: it keeps waiting for the person
    assert answered == 0 and _sent(rt) == [] and len(router.approvals()) == 1


_CLOUD_COMMAND = "gcloud compute instances delete vm-1"


@pytest.mark.asyncio
async def test_a_step_held_for_its_irreversible_cloud_command_offers_only_one_time_answers():
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under Normal, a step's irreversible cloud command waits for the person
        router, _rt, _modes = await _held_cloud_step("normal")

    # When: the person's permission request is shown
    [request] = router.approvals()

    # Then: it offers Allow once and the refusal, never Always allow, as the chat's own does
    assert [o["kind"] for o in request["options"]] == ["allow_once", "reject_once"]
    assert all(o["grant"] == {"scope": "once", "match": None} for o in request["options"])


@pytest.mark.asyncio
async def test_an_always_allow_sent_for_a_held_cloud_command_records_no_step_grant():
    from test_kas_workflows_step_gate import PERM, _shell
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under Normal, a step's irreversible cloud command waits for the person
        router, rt, _modes = await _held_cloud_step("normal")

        # When: an Always allow is sent for it anyway
        await router.answer(router.approvals()[0]["key"], "always")

        # Then: it is allowed this once, and the same command from that step asks again
        assert _sent(rt) == ["yes"]
        router.sink_for(rt).on_step_request(2, "s0", PERM, _shell(_CLOUD_COMMAND))
        await async_wait_until(lambda: router.approvals())
        assert _sent(rt) == ["yes"] and len(router.approvals()) == 1

    # And: with the command's row turned off, no standing grant answers it either
    with patch.object(soft_confirm, "off_state", return_value=_off(all_off=True)):
        router.sink_for(rt).on_step_request(3, "s0", PERM, _shell(_CLOUD_COMMAND))
        await async_wait_until(lambda: len(router.approvals()) == 2 or len(rt.responses) > 1)
    assert _sent(rt) == ["yes"] and len(router.approvals()) == 2


@pytest.mark.asyncio
async def test_a_cloud_command_a_bots_held_limit_also_holds_offers_only_one_time_answers(
    monkeypatch,
):
    from test_kas_workflows_step_gate import PERM, _shell
    from test_soft_confirm import _off

    from kiro_crew import mate_held_rules
    from kiro_crew.security import soft_confirm

    # Given: under Normal, a step's irreversible cloud command that a moved Bot's
    # held limit covers too waits for the person
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_kw: ["ask before any shell"])
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        router, rt, _modes = await _held_cloud_step("normal")

    # Then: its permission request offers Allow once and the refusal only
    [request] = router.approvals()
    assert [o["kind"] for o in request["options"]] == ["allow_once", "reject_once"]

    # When: an Always allow is sent for it anyway
    await router.answer(request["key"], "always")
    assert _sent(rt) == ["yes"]

    # Then: once neither hold covers the command, no standing grant answers it
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *_a, **_kw: [])
    with patch.object(soft_confirm, "off_state", return_value=_off(all_off=True)):
        router.sink_for(rt).on_step_request(2, "s0", PERM, _shell(_CLOUD_COMMAND))
        await async_wait_until(lambda: router.approvals() or len(rt.responses) > 1)
    assert _sent(rt) == ["yes"] and len(router.approvals()) == 1


@pytest.mark.parametrize("second_hold", [False, True])
@pytest.mark.asyncio
async def test_a_reject_always_sent_for_a_held_cloud_command_is_sent_as_reject_once(
    monkeypatch, second_hold
):
    from test_kas_workflows_step_gate import _OPTIONS
    from test_soft_confirm import _off

    from kiro_crew import mate_held_rules
    from kiro_crew.security import soft_confirm

    # Given: under Normal, a step's irreversible cloud command, held by that question
    # alone or with a moved Bot's held limit too, offered with a reject-always
    if second_hold:
        monkeypatch.setattr(
            mate_held_rules, "held_for", lambda *_a, **_kw: ["ask before any shell"]
        )
    options = [*_OPTIONS, {"optionId": "never", "kind": "reject_always", "name": "Never"}]
    with patch.object(soft_confirm, "off_state", return_value=_off()):
        router, rt, _modes = await _held_cloud_step("normal", options=options)

        # When: a reject-always is sent for it anyway
        await router.answer(router.approvals()[0]["key"], "never")

    # Then: it is refused once, never always
    assert _sent(rt) == ["no"] and router.approvals() == []


@pytest.mark.asyncio
async def test_a_step_not_held_for_a_cloud_command_keeps_always_allow_and_its_grant():
    from test_kas_workflows_step_gate import PERM, _router, _shell

    # Given: under Normal, a step's ordinary command waits for the person
    router, rt, sink, _mode, _ = await _router("normal")
    sink.on_step_request(1, "s0", PERM, _shell("ls"))
    await async_wait_until(lambda: router.approvals())
    [request] = router.approvals()
    [always] = [o for o in request["options"] if o["kind"] == "allow_always"]
    assert always["grant"] == {"scope": "step", "match": "command"}

    # When: the person picks Always allow
    await router.answer(request["key"], "always")

    # Then: the same command from that step is allowed with no question
    sink.on_step_request(2, "s0", PERM, _shell("ls"))
    await async_wait_until(lambda: len(rt.responses) == 2)
    assert _sent(rt) == ["yes", "yes"] and router.approvals() == []


@pytest.mark.parametrize("yolo_already_on", [False, True])
@pytest.mark.asyncio
async def test_turning_trust_on_leaves_a_cloud_command_waiting(yolo_already_on):
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    with patch.object(soft_confirm, "off_state", return_value=_off()):
        # Given: under Normal, a step's cloud command waits for the person, and YOLO
        # is off or was turned on by a press that answered no other request
        router, rt, modes = await _held_cloud_step("normal")
        modes["yolo"] = yolo_already_on

        # When: the owner turns Trust on for the chat
        modes["base"] = "trust"
        answered = await router.recheck_pending({"chat-1"})

    # Then: it keeps waiting, as the chat's own request does under Trust
    assert answered == 0 and _sent(rt) == [] and len(router.approvals()) == 1


def test_a_run_reads_whether_a_monitors_self_wake_runs_the_chats_turn():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_runner import _kas_turn_self_wake_reader

    # Given: a chat whose running turn is a monitor's self-wake
    slot = SimpleNamespace(turn_running=True)
    read = _kas_turn_self_wake_reader(slot, self_wake=True)

    # When / Then: the reader says so while that turn runs, and no once it ends
    assert read() is True
    slot.turn_running = False
    assert read() is False
    # A person's turn is never a self-wake.
    assert (
        _kas_turn_self_wake_reader(SimpleNamespace(turn_running=True), self_wake=False)() is False
    )


def test_a_step_reads_its_chats_unattended_state_when_it_asks():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_runner import _kas_step_unattended_reader

    # Given: an app's chat no person has opened
    slot = SimpleNamespace(unattended=True)
    read = _kas_step_unattended_reader(slot)

    # When / Then: the reader answers as the chat's own turn reads it, at that moment
    assert read() is True
    slot.unattended = False
    assert read() is False


@pytest.mark.asyncio
async def test_a_first_use_of_the_aws_access_tool_holds_a_trusted_step_for_a_person():
    router, rt, sink, _, _ = await _real_identity_router("trust")
    await _ask_framed(sink, 1, _AWS_FRAME, _AWS_REQ)
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == [] and len(router.approvals()) == 1
