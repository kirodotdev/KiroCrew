"""A person's allow of a held step pins its programs, as the chat turn's card does (#63028)."""

from __future__ import annotations

import os
import types
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, framed_identity, make_router, name_chat_session

from kiro_crew import name_grant, platform_compat
from kiro_crew.kas_workflows import router_gate, wire
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="resolution fixtures rely on the POSIX execute bit and a ':'-joined PATH",
)

PERM = "session/request_permission"
_COMMAND = "python run.py"


def _program(directory, name: str) -> None:
    path = directory / name
    path.write_bytes(b"\x7fELF\x02\x01\x01\x00 not a real binary\n")
    path.chmod(0o700)


@pytest.fixture(autouse=True)
def shim_python(interpreter_root, monkeypatch):
    """A version manager's ``python`` shim, which only a person's approval vouches for.

    The system directories carry ``python3`` alone, so the shim shadows nothing: a
    shim that shadowed a system program would be refused even once pinned.
    """
    system_dir = interpreter_root / "usr" / "bin"
    user_dir = interpreter_root / "home" / ".local" / "share" / "mise" / "shims"
    system_dir.mkdir(parents=True)
    user_dir.mkdir(parents=True)
    _program(system_dir, "python3")
    _program(user_dir, "python")
    monkeypatch.setattr(
        name_grant,
        "_agent_search_path",
        lambda: os.pathsep.join([str(user_dir), str(system_dir)]),
    )
    monkeypatch.setattr(
        platform_compat,
        "trusted_system_bin",
        lambda name: str(system_dir / name) if (system_dir / name).is_file() else None,
    )
    monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())
    monkeypatch.setattr(name_grant, "_path_is_ambiguous", lambda: False)
    name_grant._PINS.clear()
    yield
    name_grant._PINS.clear()


def _shell(command: str = _COMMAND) -> dict[str, Any]:
    return {
        "sessionId": "s0",
        "toolCall": {
            "toolCallId": "tc-1",
            "title": f"Run {command}",
            "rawInput": {"command": command},
        },
        "options": [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Reject"},
        ],
    }


async def _router():
    router = make_router(audit=lambda **_kw: None)
    name_chat_session(router)
    mode = ["normal"]
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: (mode[0], mode[0]),
        identity=lambda: ("", "", "dashboard:chat-1"),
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
    return router, rt, sink, mode


def _sent(rt: FakeRuntime) -> list[str | None]:
    return [result.get("outcome", {}).get("optionId") for _rid, result in rt.responses]


async def _answer_held_then_ask_under_trust(option: str, *, standing: bool = True):
    router, rt, sink, mode = await _router()
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals())
    await router.answer(router.approvals()[0]["key"], option, standing=standing)
    await async_wait_until(lambda: rt.responses)
    mode[0] = "trust"
    sink.on_step_request(2, "s0", PERM, _shell())
    await async_wait_until(lambda: len(rt.responses) == 2 or router.approvals())
    return router, rt


@pytest.mark.asyncio
async def test_an_owners_allow_pins_the_program_so_trust_then_approves_it():
    router, rt = await _answer_held_then_ask_under_trust("yes")
    assert _sent(rt) == ["yes", "yes"]
    assert router.approvals() == []


@pytest.mark.parametrize(
    ("option", "standing", "first"), [("no", True, "no"), ("yes", False, "yes")]
)
@pytest.mark.asyncio
async def test_a_reject_or_a_press_that_gives_no_standing_answer_pins_nothing(
    option, standing, first
):
    router, rt = await _answer_held_then_ask_under_trust(option, standing=standing)
    assert _sent(rt) == [first], "the unpinned program still waits for a person under Trust"
    assert len(router.approvals()) == 1
    assert not name_grant._PINS


@pytest.mark.parametrize("held", ("plan", "unreadable"))
@pytest.mark.asyncio
async def test_a_plan_or_an_unreadable_command_pins_nothing(held):
    event, _why = framed_identity(_shell())
    approval = types.SimpleNamespace(
        gate_event=event, is_plan=held == "plan", command_unreadable=held == "unreadable"
    )
    await router_gate._pin_allowed_programs(approval)
    assert not name_grant._PINS
    approval.is_plan = approval.command_unreadable = False
    await router_gate._pin_allowed_programs(approval)
    assert name_grant._PINS, "the same step allowed as a readable command pins"
