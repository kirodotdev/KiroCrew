"""A waiting step is not approved once Kiro Workflows is turned off, and keeps waiting.

A person's Allow once, and the sweep a move to Trust or YOLO runs, judge a waiting
step again (the input screen and the tool gate) before its approval is sent. The
switch is read right before the approval goes to Kiro Agent, and a switch read as
off while the step is judged is not a refusal: in both cases nothing is sent and the
step's permission request stays, until a Stop answers it. These tests turn the
switch off inside the input screen, before the step is judged again, right after
an approval's security-log row is written, or while the approval waits for the
write lock.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session

from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router_base import KasWorkflowError
from kiro_crew.security import soft_confirm
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

_PERM = "session/request_permission"
_CLOUD = "gcloud compute instances delete vm-1"
_WRITE = "touch notes/out.txt"
_OPTIONS = [
    {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
    {"optionId": "no", "kind": "reject_once", "name": "Reject"},
]
_WITH_ALWAYS = [*_OPTIONS, {"optionId": "always", "kind": "allow_always", "name": "Always"}]
_NOTHING_OFF = soft_confirm.OffState(all_off=False, off_ids=frozenset(), on_ids=frozenset())


class _Chat:
    """Chat-1's mode, the switch, and which check turns the switch off while it runs."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.on = True
        self.off_in_screen = False
        self.off_in_name_check = False
        self.off_after_approval_row = False
        self.off_at_write = False

    def log(self, audits: list[dict[str, Any]], row: dict[str, Any]) -> None:
        audits.append(row)
        if self.off_after_approval_row and row.get("outcome") in ("auto_approved", "approved"):
            self.on = False

    async def name_check(self, _command: str) -> None:
        if self.off_in_name_check:
            self.on = False
        return None

    def read_mode(self, _from_channel: bool) -> tuple[str, str]:
        return {"normal": ("normal", ""), "trust": ("trust", "trust")}.get(
            self.mode, ("trust", "yolo")
        )

    def screen(self, *_args: Any) -> None:
        if self.off_in_screen:
            self.on = False
        return None


class _SwitchOffAtWrite(FakeRuntime):
    """A runtime that turns the switch off once an answer holds the write lock, if asked."""

    def __init__(self, chat: _Chat) -> None:
        super().__init__()
        self._chat = chat

    async def send_response(self, request_id, result, *, withdrawal_check=None):
        if self._chat.off_at_write:
            self._chat.on = False
        await super().send_response(request_id, result, withdrawal_check=withdrawal_check)


def _step_router(chat: _Chat, audits: list[dict[str, Any]]):
    """Run w0 of chat-1 with step a working in session s0; every security-log row in *audits*."""
    router = make_router(
        audit=lambda **kw: chat.log(audits, kw),
        name_grant=chat.name_check,
        input_screen=chat.screen,
        workflows_on=lambda: chat.on,
    )
    name_chat_session(router)
    router.note_chat_session(
        "chat-1", None, mode=chat.read_mode, identity=lambda: ("", "", "dashboard:chat-1")
    )
    rt = _SwitchOffAtWrite(chat)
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
    return router, rt, sink


async def _asks(router, rt: FakeRuntime, sink, rid: int, command: str, options=_OPTIONS) -> None:
    """Step a asks to run *command*; returns once it is answered or waits for a person."""
    params = {
        "sessionId": "s0",
        "toolCall": {
            "toolCallId": f"tc-{rid}",
            "title": f"Run {command}",
            "rawInput": {"command": command},
        },
        "options": list(options),
    }
    sink.on_step_request(rid, "s0", _PERM, params)
    await async_wait_until(lambda: router.approvals() or rt.responses)


async def _waiting_step(chat: _Chat, command: str):
    """Run w0's step in chat-1 asks to run *command*, and its request waits for a person."""
    router, rt, sink = _step_router(chat, [])
    await _asks(router, rt, sink, 1, command)
    assert rt.responses == [] and len(router.approvals()) == 1
    return router, rt


def _sent(rt: FakeRuntime) -> list[str | None]:
    return [result.get("outcome", {}).get("optionId") for _rid, result in rt.responses]


def _turn_off(chat: _Chat, when: str) -> None:
    if when == "while-judged":
        chat.off_in_screen = True
    else:
        chat.on = False


async def _allow_once(router) -> str | None:
    """A person's Allow once on the waiting step: the error it shows, or None."""
    [approval] = router.approvals()
    try:
        await router.answer(approval["key"], "yes")
    except KasWorkflowError as exc:
        return str(exc)
    return None


async def _sweep(router, chat: _Chat, mode: str) -> None:
    """The chat moved to *mode* (Trust or YOLO), and the move's sweep run."""
    chat.mode = mode
    await router.recheck_pending(approving={"chat-1"}, yolo_on={"chat-1"} if mode == "yolo" else ())


@pytest.mark.parametrize("when", ["while-judged", "before-judged"])
async def test_a_persons_allow_once_sends_nothing_once_workflows_are_off(when):
    # Given: a step's write waiting for a person in a Normal chat
    chat = _Chat("normal")
    with patch.object(soft_confirm, "off_state", return_value=_NOTHING_OFF):
        router, rt = await _waiting_step(chat, _WRITE)

        # When: the person allows it once, and workflows are turned off while the
        # step is judged again, or before
        _turn_off(chat, when)
        shown = await _allow_once(router)

    # Then: no answer reaches Kiro Agent, the request still waits, and the person is told why
    assert _sent(rt) == [] and len(router.approvals()) == 1
    assert shown is not None and "turned off" in shown


@pytest.mark.parametrize("when", ["while-judged", "before-judged"])
@pytest.mark.parametrize(
    "mode, start, command", [("trust", "normal", _WRITE), ("yolo", "trust", _CLOUD)]
)
async def test_a_trust_or_yolo_sweep_sends_nothing_once_workflows_are_off(
    mode, start, command, when
):
    # Given: a step's request waiting for a person: a write under Normal, or a cloud
    # command that cannot be undone under Trust
    chat = _Chat(start)
    with patch.object(soft_confirm, "off_state", return_value=_NOTHING_OFF):
        router, rt = await _waiting_step(chat, command)

        # When: the chat moves to Trust or YOLO, and workflows are turned off while
        # the sweep judges the step again, or before
        _turn_off(chat, when)
        await _sweep(router, chat, mode)

    # Then: no answer reaches Kiro Agent, and the request still waits
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.parametrize(
    "answer, start, command",
    [("person", "normal", _WRITE), ("trust", "normal", _WRITE), ("yolo", "trust", _CLOUD)],
)
async def test_with_workflows_left_on_the_waiting_step_is_approved(answer, start, command):
    # Given: a step's request waiting for a person, with workflows left on
    chat = _Chat(start)
    with patch.object(soft_confirm, "off_state", return_value=_NOTHING_OFF):
        router, rt = await _waiting_step(chat, command)

        # When: the person allows it once, or the chat moves to Trust or YOLO
        if answer == "person":
            assert await _allow_once(router) is None
        else:
            await _sweep(router, chat, answer)

    # Then: Kiro Agent gets the allow, and nothing waits any more
    assert _sent(rt) == ["yes"] and router.approvals() == []


async def _granted_step(chat: _Chat, audits: list[dict[str, Any]]):
    """Step a's person picked Always for its write, which Kiro Agent was sent as an allow once."""
    router, rt, sink = _step_router(chat, audits)
    await _asks(router, rt, sink, 1, _WRITE, _WITH_ALWAYS)
    await router.answer(router.approvals()[0]["key"], "always")
    assert _sent(rt) == ["yes"]
    rt.responses.clear()
    return router, rt, sink


def _auto_approved(audits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in audits if row.get("outcome") == "auto_approved"]


async def test_a_step_grant_sends_nothing_once_workflows_go_off_before_its_send():
    # Given: a Normal chat whose step holds the person's Always for its write
    chat = _Chat("normal")
    router, rt, sink = await _granted_step(chat, [])

    # When: the step asks for the same write, and workflows are turned off during the
    # name-grant check, after the admission's own switch read
    chat.off_in_name_check = True
    await _asks(router, rt, sink, 2, _WRITE, _WITH_ALWAYS)

    # Then: no approval reaches Kiro Agent, and the request waits for a person
    assert _sent(rt) == [] and len(router.approvals()) == 1


async def test_a_new_request_under_trust_is_held_once_workflows_go_off_before_its_send():
    # Given: a Trust chat whose step has not asked yet
    chat = _Chat("trust")
    router, rt, sink = _step_router(chat, [])

    # When: the step asks for a write, and workflows are turned off during the
    # name-grant check, after the admission's own switch read
    chat.off_in_name_check = True
    await _asks(router, rt, sink, 1, _WRITE)

    # Then: no approval reaches Kiro Agent, and the request waits for a person
    assert _sent(rt) == [] and len(router.approvals()) == 1


async def test_a_step_grant_that_finds_workflows_off_writes_one_approval_row():
    # Given: a Trust chat whose step holds the person's Always for its write
    chat, audits = _Chat("normal"), []
    router, rt, sink = await _granted_step(chat, audits)
    chat.mode = "trust"

    # When: the step asks for the same write, and workflows are turned off during the
    # grant's name-grant check
    chat.off_in_name_check = True
    await _asks(router, rt, sink, 2, _WRITE, _WITH_ALWAYS)

    # Then: the request is held at once: one approval row, the grant's, and nothing sent
    assert [row["metadata"]["reason"] for row in _auto_approved(audits)] == ["step_always"]
    assert _sent(rt) == [] and len(router.approvals()) == 1


async def _approve(path: str, router, rt: FakeRuntime, sink, chat: _Chat) -> int:
    """The approval *path* takes for a step request; returns that request's id."""
    if path == "step-grant":
        await _asks(router, rt, sink, 2, _WRITE, _WITH_ALWAYS)
        return 2
    if path == "trust":
        await _asks(router, rt, sink, 1, _WRITE)
    elif path == "sweep":
        await _sweep(router, chat, "trust")
    else:
        shown = await _allow_once(router)
        assert shown is not None and "turned off" in shown
    return 1


@pytest.mark.parametrize("path", ["step-grant", "trust", "sweep", "person"])
async def test_an_approval_the_switch_withholds_gets_a_row_naming_its_request(path):
    # Given: a step that holds the person's Always for its write, a Trust chat's step
    # that has not asked yet, or a step's write waiting for a person in a Normal chat
    chat, audits = _Chat("trust" if path == "trust" else "normal"), []
    with patch.object(soft_confirm, "off_state", return_value=_NOTHING_OFF):
        if path == "step-grant":
            router, rt, sink = await _granted_step(chat, audits)
        else:
            router, rt, sink = _step_router(chat, audits)
        if path in ("sweep", "person"):
            await _asks(router, rt, sink, 1, _WRITE)
        before = len(audits)

        # When: the step grant, Trust, the Trust sweep or the person's Allow once approves
        # it, and workflows are turned off right after its approval row is written
        chat.off_after_approval_row = True
        rid = await _approve(path, router, rt, sink, chat)

    # Then: a withheld row names the same request as the approval row, and nothing is sent
    _assert_withheld(audits, before, rid, path, rt, router)


@pytest.mark.parametrize("path", ["step-grant", "trust", "sweep", "person"])
async def test_an_approval_is_withheld_when_workflows_go_off_while_it_waits_for_the_write_lock(
    path,
):
    # Given: a step that holds the person's Always for its write, a Trust chat's step
    # that has not asked yet, or a step's write waiting for a person in a Normal chat
    chat, audits = _Chat("trust" if path == "trust" else "normal"), []
    with patch.object(soft_confirm, "off_state", return_value=_NOTHING_OFF):
        if path == "step-grant":
            router, rt, sink = await _granted_step(chat, audits)
        else:
            router, rt, sink = _step_router(chat, audits)
        if path in ("sweep", "person"):
            await _asks(router, rt, sink, 1, _WRITE)
        before = len(audits)

        # When: the step grant, Trust, the Trust sweep or the person's Allow once approves
        # it, and workflows are turned off once its answer holds the write lock
        chat.off_at_write = True
        rid = await _approve(path, router, rt, sink, chat)

    # Then: a withheld row names the same request as the approval row, and nothing is sent
    _assert_withheld(audits, before, rid, path, rt, router)


def _assert_withheld(
    audits: list[dict[str, Any]], before: int, rid: int, path: str, rt: FakeRuntime, router
) -> None:
    """Request *rid* has its approval row and one withheld row after *before*, and waits."""
    rows = [row for row in audits[before:] if row.get("request_id") == str(rid)]
    approval = "approved" if path == "person" else "auto_approved"
    assert [row["outcome"] for row in rows] == [approval, "withheld"]
    approved, withheld = rows
    for field in ("session_key", "tool_name", "tool_kind", "request_id"):
        assert withheld[field] == approved[field]
    assert withheld["metadata"]["workflowId"] == approved["metadata"]["workflowId"] == "w0"
    assert withheld["metadata"]["nodeId"] == approved["metadata"]["nodeId"] == "a"
    assert withheld["metadata"]["reason"] == "Kiro Workflows is turned off"
    assert not withheld.get("critical")
    assert _sent(rt) == [] and len(router.approvals()) == 1
