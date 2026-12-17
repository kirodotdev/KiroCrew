"""A step's request is judged under the chat's mode as it stands once its hooks have run.

The router reads the chat's mode for a step's request once, after the PreToolUse
hooks the gate fires, and that one reading decides whether the question before an
irreversible cloud command holds it, whether a step grant applies, and whether
Trust, Trust reads or YOLO approves it. These tests switch the mode inside a hook.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session

from kiro_crew.kas_workflows import wire
from kiro_crew.security import soft_confirm
from kiro_crew.testing.wait import async_wait_until

_PERM = "session/request_permission"
_CLOUD = "gcloud compute instances delete vm-1"
_WRITE = "touch notes/out.txt"
_OPTIONS = [
    {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
    {"optionId": "always", "kind": "allow_always", "name": "Always"},
    {"optionId": "no", "kind": "reject_once", "name": "Reject"},
]
_NOTHING_OFF = soft_confirm.OffState(all_off=False, off_ids=frozenset(), on_ids=frozenset())


async def _no_name_refusal(_command: str) -> None:
    return None


def _router(modes: dict[str, bool]):
    """Run w0's step ``a`` in session s0, in chat-1, whose mode *modes* holds."""
    audits: list[dict[str, Any]] = []
    router = make_router(audit=lambda **kw: audits.append(kw), name_grant=_no_name_refusal)
    name_chat_session(router)

    def read(_from_channel: bool) -> tuple[str, str]:
        if modes["yolo"]:
            return "trust", "yolo"
        if modes["trust"]:
            return "trust", "trust"
        return "normal", ""

    router.note_chat_session(
        "chat-1", None, mode=read, identity=lambda: ("", "", "dashboard:chat-1")
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {
            "workflowId": "w0",
            "parentSessionId": "acp-parent",
            "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
        },
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    return router, rt, sink, audits


def _hook_switches(monkeypatch: pytest.MonkeyPatch, modes: dict[str, bool], **to: bool) -> None:
    """A PreToolUse hook that sets *modes* to *to* while it runs, and blocks nothing."""
    from kiro_crew import hooks as hooks_mod

    real_pre = hooks_mod.permission_pre_tool_block

    async def _pre(*args: Any, **kwargs: Any) -> Any:
        modes.update(to)
        return await real_pre(*args, **kwargs)

    monkeypatch.setattr(hooks_mod, "permission_pre_tool_block", _pre)


async def _step_asks(router, rt: FakeRuntime, sink, command: str) -> None:
    params = {
        "sessionId": "s0",
        "toolCall": {
            "toolCallId": "tc-1",
            "title": f"Run {command}",
            "rawInput": {"command": command},
        },
        "options": list(_OPTIONS),
    }
    with patch.object(soft_confirm, "off_state", return_value=_NOTHING_OFF):
        sink.on_step_request(1, "s0", _PERM, params)
        await async_wait_until(lambda: router.approvals() or rt.responses)


def _sent(rt: FakeRuntime) -> list[str | None]:
    return [result.get("outcome", {}).get("optionId") for _rid, result in rt.responses]


@pytest.mark.asyncio
async def test_yolo_turned_off_while_the_hooks_run_holds_the_steps_cloud_command(monkeypatch):
    # Given: a chat with Trust and YOLO on, whose PreToolUse hook turns YOLO off while it runs
    modes = {"trust": True, "yolo": True}
    router, rt, sink, audits = _router(modes)
    _hook_switches(monkeypatch, modes, yolo=False)

    # When: a step asks to run a cloud command that cannot be undone
    await _step_asks(router, rt, sink, _CLOUD)

    # Then: it waits for the person, and Trust approves nothing
    assert _sent(rt) == [] and len(router.approvals()) == 1
    assert [a for a in audits if a["outcome"] == "auto_approved"] == []


@pytest.mark.asyncio
async def test_trust_turned_off_while_the_hooks_run_holds_the_steps_write(monkeypatch):
    # Given: a chat with Trust on, whose PreToolUse hook turns Trust off while it runs
    modes = {"trust": True, "yolo": False}
    router, rt, sink, _audits = _router(modes)
    _hook_switches(monkeypatch, modes, trust=False)

    # When: a step asks to write a file
    await _step_asks(router, rt, sink, _WRITE)

    # Then: it waits for the person
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.parametrize(
    "yolo, command, want",
    [(True, _CLOUD, "yes"), (False, _CLOUD, "held"), (False, _WRITE, "yes")],
    ids=["yolo-cloud", "trust-cloud", "trust-write"],
)
@pytest.mark.asyncio
async def test_a_hook_that_switches_nothing_keeps_the_chats_answer(
    monkeypatch, yolo, command, want
):
    # Given: a chat with Trust on, and YOLO as given, whose PreToolUse hook changes nothing
    modes = {"trust": True, "yolo": yolo}
    router, rt, sink, audits = _router(modes)
    _hook_switches(monkeypatch, modes)

    # When: a step asks to run the command
    await _step_asks(router, rt, sink, command)

    # Then: YOLO approves the cloud command with its audit row, Trust holds it and
    # approves the write
    if want == "held":
        assert _sent(rt) == [] and len(router.approvals()) == 1
    else:
        assert _sent(rt) == ["yes"] and router.approvals() == []
        [row] = [a for a in audits if a["outcome"] == "auto_approved"]
        assert row["metadata"]["reason"] == ("yolo" if yolo else "trust")
