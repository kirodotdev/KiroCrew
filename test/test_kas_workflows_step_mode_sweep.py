"""A held workflow step is approved by a mode change only where the chat's own held calls are.

On the chat's own turn, a held call is approved by a mode change only when the mode
picker itself is set to Trust or YOLO (``apply_approval_mode``'s sweep). A change to
Trust reads approves nothing that already waits, and a Trust, Trust reads or YOLO
press on one of the chat's permission requests answers that one request. A held
step gets the same: the picker set to Trust approves it, the other changes leave it
held. Every change still judges a held step again, so a rule that refuses it now
rejects it. The picker set to YOLO also runs a step that only the question before
a cloud command that cannot be undone holds, as a live YOLO would not have asked.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_mode_security_helpers import (  # noqa: F401 -- fixtures are requested by name
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard import chat_yolo
from kiro_crew.dashboard.chat_handlers import api_chat_mode, api_chat_slot_approve
from kiro_crew.dashboard.chat_runner import _kas_step_identity_reader, _kas_step_mode_reader
from kiro_crew.dashboard.state import SlotOrigin, row_mid
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until


@web.middleware
async def _dashboard_owner_request(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _app(state) -> web.Application:
    app = web.Application(middlewares=[_dashboard_owner_request])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)
    return app


async def _no_name_refusal(_command: str):
    return None


@pytest.fixture
def held(state, monkeypatch):
    """Chat ``s1`` in Normal with one step's ``ls`` held for a person, on the live router."""
    from kiro_crew.kas_workflows import chat as kas_chat
    from kiro_crew.kas_workflows import router as router_mod

    slot = state.get_or_create_slot("s1", origin=SlotOrigin.USER)
    refuse = [False]
    router = make_router(
        audit=lambda **_kw: None,
        name_grant=_no_name_refusal,
        screen=lambda _c: "a rule refuses it" if refuse[0] else None,
    )
    name_chat_session(router, "s1")
    router.note_chat_session(
        "s1",
        None,
        _kas_step_mode_reader(state, slot),
        identity=_kas_step_identity_reader(slot),
    )
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    tree = [{"type": "step", "id": "a", "label": "Do"}]
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": tree},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    return router, rt, slot, refuse, sink


async def _hold(held) -> tuple:
    """The step asks for ``ls`` under Normal and is held for a person."""
    router, rt, slot, refuse, sink = held
    sink.on_step_request(1, "s0", PERM, _shell("ls"))
    await async_wait_until(lambda: router.approvals())
    return router, rt, slot, refuse


async def _pick(state, mode: str, slot: str = "s1") -> None:
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/mode", json={"mode": mode, "slot": slot})
        assert resp.status == 200, await resp.text()


async def _press(state, slot, action: str) -> None:
    """A person presses *action* on one of the chat's own permission requests."""
    row = slot.append(
        "permission", "Tool", json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    )
    future = asyncio.get_running_loop().create_future()
    slot.register_approval("req-1", future, row)
    # The YOLO press names the request alone: the instance-bound native answer
    # takes no YOLO.
    body = {"request_id": "req-1", "action": action}
    if action != "yolo":
        body.update(origin="native", request_mid=row_mid(row))
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/s1/approve", json=body)
        assert resp.status == 200, await resp.text()
    assert future.done(), "the press answered the chat's own request"


@pytest.mark.asyncio
async def test_a_change_to_trust_reads_leaves_a_held_step_held(state, held):
    # Given: a step's read-only ls held while the chat was in Normal
    router, rt, slot, _refuse = await _hold(held)
    # When: the person sets the chat's mode picker to Trust reads
    await _pick(state, "trust_reads")
    # Then: the step still waits for the person, as the chat's own held calls do
    assert slot._trust_reads is True
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.parametrize("action", ["trust", "trust_reads", "yolo"])
@pytest.mark.asyncio
async def test_a_trust_press_on_one_of_the_chats_requests_leaves_a_held_step_held(
    state, held, action, monkeypatch
):
    # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    # Given: a step's ls held while the chat was in Normal
    router, rt, slot, _refuse = await _hold(held)
    # When: the person presses Trust, Trust reads or YOLO on one of the chat's own requests
    await _press(state, slot, action)
    # Then: that press answered its own request, and the step still waits
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_trust_picked_for_another_chat_leaves_a_held_step_held(state, held):
    # Given: a step's ls held in chat s1, which a Trust press then put in Trust
    router, rt, slot, _refuse = await _hold(held)
    state.get_or_create_slot("s2", origin=SlotOrigin.USER)
    await _press(state, slot, "trust")
    assert slot._trust is True
    # When: the person sets chat s2's mode picker to Trust
    await _pick(state, "trust", "s2")
    # Then: s1's step still waits, as s1's own held calls would
    assert _sent(rt) == [] and len(router.approvals()) == 1
    # And: s1's own picker set to Trust approves it
    await _pick(state, "trust")
    await async_wait_until(lambda: rt.responses)
    assert _sent(rt) == ["yes"] and router.approvals() == []


@pytest.mark.asyncio
async def test_a_trust_reads_answer_on_the_chats_own_request_leaves_a_held_step_held(
    tmp_path, monkeypatch
):
    from chat_runner_coverage_helpers import (
        _answer_card,
        _complete,
        _drive,
        _permission,
        _runner_state,
        _set_stream,
        _slot,
    )

    from kiro_crew.kas_workflows import chat as kas_chat
    from kiro_crew.kas_workflows import router as router_mod

    # Given: chat chat-cov-1 in Normal with a step's ls held, on the live router
    state, client = _runner_state(tmp_path)
    slot = _slot()
    state._slots[slot.key] = slot
    router = make_router(audit=lambda **_kw: None, name_grant=_no_name_refusal)
    name_chat_session(router, slot.key)
    router.note_chat_session(
        slot.key,
        None,
        _kas_step_mode_reader(state, slot),
        identity=_kas_step_identity_reader(slot),
    )
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    tree = [{"type": "step", "id": "a", "label": "Do"}]
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": tree},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    sink.on_step_request(1, "s0", PERM, _shell("ls"))
    await async_wait_until(lambda: router.approvals())
    # When: the person answers one of the chat's own requests with Trust reads
    _set_stream(client, [_permission(), _complete()])
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved_trust_reads")
    await _drive(state, slot)
    # Then: the chat is in Trust reads and the step still waits for the person
    assert slot._trust_reads is True
    client.approve_tool.assert_awaited_once_with("req-cov-1")
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_the_picker_set_to_trust_approves_a_held_step(state, held):
    # Given: a step's ls held while the chat was in Normal
    router, rt, _slot, _refuse = await _hold(held)
    # When: the person sets the chat's mode picker to Trust
    await _pick(state, "trust")
    # Then: the step is approved, as the chat's own held calls are
    await async_wait_until(lambda: rt.responses)
    assert _sent(rt) == ["yes"] and router.approvals() == []


_CLOUD = "gcloud compute instances delete vm-1"


async def _hold_cloud(state, held, base: str) -> tuple:
    """Under *base* (``normal`` or ``trust``, picked first), a step's irreversible
    cloud command waits for the person on the question before it."""
    router, rt, slot, refuse, sink = held
    if base == "trust":
        await _pick(state, "trust")
    sink.on_step_request(1, "s0", PERM, _shell(_CLOUD))
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert _sent(rt) == [] and len(router.approvals()) == 1
    return router, rt


@pytest.fixture
def cloud_asks():
    """The soft confirm row of :data:`_CLOUD` on, so the command asks once."""
    from test_soft_confirm import _off

    from kiro_crew.security import soft_confirm

    with patch.object(soft_confirm, "off_state", return_value=_off()):
        yield


@pytest.fixture
def gateway_yolo(monkeypatch):
    """YOLO is on the whole gateway in Settings, so the picker's YOLO is not refused."""
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)


@pytest.mark.parametrize("base", ["normal", "trust"])
@pytest.mark.asyncio
async def test_the_picker_set_to_yolo_runs_a_step_only_its_cloud_question_holds(
    state, held, cloud_asks, gateway_yolo, base
):
    # Given: under Normal or Trust, a step's irreversible cloud command waits on its question
    router, rt = await _hold_cloud(state, held, base)
    # When: the person sets the chat's mode picker to YOLO
    await _pick(state, "yolo")
    # Then: the step goes ahead, as a live YOLO would have run it without asking
    await async_wait_until(
        lambda: rt.responses, describe=lambda: f"the step still waits: {router.approvals()}"
    )
    assert _sent(rt) == ["yes"] and router.approvals() == []


def _second_hold(monkeypatch, kind: str) -> list[bool]:
    """A second hold of *kind* on the step's call, on while the returned flag is true."""
    from kiro_crew import mate_held_rules, web_ask_rule

    on = [True]
    if kind == "held-phrase":
        monkeypatch.setattr(
            web_ask_rule,
            "held_phrases",
            lambda _e: ["the organization's policy asks"] if on[0] else [],
        )
    else:
        monkeypatch.setattr(
            mate_held_rules,
            "held_for",
            lambda *_a, **_kw: ["ask before any shell"] if on[0] else [],
        )
    return on


@pytest.mark.parametrize("kind", ["held-phrase", "bot-limit"])
@pytest.mark.asyncio
async def test_the_picker_set_to_yolo_leaves_a_cloud_step_another_hold_covers_waiting(
    state, held, cloud_asks, gateway_yolo, monkeypatch, kind
):
    # Given: a step's irreversible cloud command that an organization's ask or a
    # moved Bot's held limit also covers
    _second_hold(monkeypatch, kind)
    router, rt = await _hold_cloud(state, held, "normal")
    # When: the person sets the chat's mode picker to YOLO
    await _pick(state, "yolo")
    # Then: the step keeps waiting for the person
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_the_picker_set_to_yolo_leaves_a_cloud_step_waiting_whose_other_hold_lifted(
    state, held, cloud_asks, gateway_yolo, monkeypatch
):
    # Given: a step's cloud command an organization's ask also held when it asked,
    # an ask that is lifted before the picker is set
    on = _second_hold(monkeypatch, "held-phrase")
    router, rt = await _hold_cloud(state, held, "normal")
    on[0] = False
    # When: the person sets the chat's mode picker to YOLO
    await _pick(state, "yolo")
    # Then: it keeps waiting, as YOLO would still have asked about it when it asked
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_the_picker_set_to_yolo_leaves_a_cloud_step_waiting_whose_event_was_not_kept(
    state, held, cloud_asks, gateway_yolo, monkeypatch
):
    from kiro_crew.kas_workflows import router_gate

    # Given: a step's cloud command that waits on its question alone, held with no
    # identity event its checks could read again
    monkeypatch.setattr(router_gate, "_retained_event", lambda _event: None)
    router, rt = await _hold_cloud(state, held, "normal")
    # When: the person sets the chat's mode picker to YOLO
    await _pick(state, "yolo")
    # Then: it keeps waiting for the person, not rejected
    assert _sent(rt) == [] and len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_a_change_that_approves_nothing_still_rejects_a_step_a_rule_now_refuses(state, held):
    # Given: a step's ls held while the chat was in Normal, and a rule that lands meanwhile
    router, rt, _slot, refuse = await _hold(held)
    refuse[0] = True
    # When: the person sets the chat's mode picker to Trust reads
    await _pick(state, "trust_reads")
    # Then: the step is judged again and rejected
    await async_wait_until(lambda: rt.responses)
    assert _sent(rt) == ["no"] and router.approvals() == []
