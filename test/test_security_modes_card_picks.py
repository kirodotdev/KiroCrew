"""A mode the owner picks on an approval card is that chat's own pick.

An All chats press reaches every chat the owner drives, own picks included
(``mode_scope.all_chats_targets``), and yields to a pick that began after it read
its targets. The picker starts its pick with ``mode_scope.begin_pick``; a Reads
or Trust chosen on a tool card (``api_chat_slot_approve``) starts one the same
way, so a press in flight yields to the card, a later press still reaches it,
and only the owner's press is the chat's own pick. As a picker pick is, it is on
disk before it is answered: a card's Trust before the press gets its reply, a
card's Reads when the chat's turn takes the card's answer
(``mode_scope.record_or_notify``).
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_trust_restart, mode_scope
from kiro_crew.dashboard.state import _ChatSlot


def _make_app(state) -> web.Application:
    from kiro_crew.dashboard.chat import api_chat_slot_approve

    @web.middleware
    async def _as_the_owner(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_as_the_owner])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)
    return app


def _chat_with_a_card(tmp_path):
    state = _make_state(tmp_path)
    slot = _ChatSlot(key="slot-1")
    state._slots["slot-1"] = slot
    state.sessions.set_approval_policy = MagicMock()
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    slot._approval_futures["req-1"] = fut
    slot.messages.append(
        {
            "role": "permission",
            "content": "Tool",
            "cls": json.dumps({"request_id": "req-1", "trust_grantable": "1"}),
        }
    )
    return state, slot, fut


async def _press(state, action: str) -> int:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/slot-1/approve", json={"action": action, "request_id": "req-1"}
        )
        return resp.status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "outcome"), [("trust_reads", "approved_trust_reads"), ("trust", "approved")]
)
async def test_a_later_all_chats_press_reaches_a_card_pick_too(
    tmp_path, action: str, outcome: str
) -> None:
    state, slot, fut = _chat_with_a_card(tmp_path)
    assert slot in mode_scope.all_chats_targets(state)
    assert await _press(state, action) == 200
    assert fut.result() == outcome
    assert slot._mode_own_pick is True
    # A later All chats press reaches every chat the owner drives, own picks included.
    assert slot in mode_scope.all_chats_targets(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["trust_reads", "trust"])
async def test_a_card_pick_that_took_effect_leaves_no_provisional_share(
    tmp_path, action: str
) -> None:
    state, slot, _fut = _chat_with_a_card(tmp_path)
    assert await _press(state, action) == 200
    assert slot._mode_own_pick is True
    assert mode_scope._provisional_picks(state) == {}


def _kept_before_the_restart(slot) -> chat_trust_restart.HeldMode:
    return chat_trust_restart.HeldMode(slot.key, "trust_reads", mode_scope._session_of(slot), True)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["trust", "trust_reads"])
async def test_a_card_pick_during_the_boot_restore_wins_over_the_kept_mode(
    tmp_path, action: str
) -> None:
    state, slot, _fut = _chat_with_a_card(tmp_path)
    assert await _press(state, action) == 200
    # The restore reaches this chat, or another one of its session, after the press.
    assert chat_trust_restart._restore_kept(state, slot, _kept_before_the_restart(slot)) is False
    assert slot._trust is (action == "trust")


@pytest.mark.asyncio
async def test_a_slack_card_trust_during_the_boot_restore_wins_over_the_kept_mode(tmp_path) -> None:
    from kiro_crew.messaging.session_trust import clear_trusted_sessions
    from kiro_crew.slack import handler

    state, slot, _fut = _chat_with_a_card(tmp_path)
    card = handler._LinkedApproval(
        request_id="req-1",
        session_key=mode_scope._session_of(slot),
        trust_grantable=True,
        slot_key=slot.key,
    )
    try:
        with patch.object(handler, "_dashboard_state", state):
            assert handler._grant_linked_trust(card, MagicMock()) is True
    finally:
        clear_trusted_sessions()
    assert chat_trust_restart._restore_kept(state, slot, _kept_before_the_restart(slot)) is False
    assert slot._trust is True


def test_approve_for_me_turned_off_is_a_pick_the_boot_restore_does_not_undo(monkeypatch):
    """The kept mode of a chat still being restored never comes back over the owner's off."""
    from test_kas_approve_for_me import _route_app

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import slot_effort

    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(
        slot_effort,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)
    monkeypatch.setattr(mode_scope, "after_pick", AsyncMock())
    slot = _ChatSlot("test")
    session = chat_handlers.effective_session_key(slot)
    app = _route_app(slot)
    state = app["state"]
    state._approve_for_me_keys = {session}

    async def _run() -> int:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/test/approve-for-me", json={"enabled": False})
            return resp.status

    assert asyncio.run(_run()) == 200
    kept = chat_trust_restart.HeldMode("test", "approve_for_me", session, True)
    assert chat_trust_restart._restore_kept(state, slot, kept) is False
    assert state._approve_for_me_keys == set()


@pytest.mark.asyncio
async def test_an_all_chats_press_in_flight_yields_to_a_card_pick(tmp_path) -> None:
    state, slot, _fut = _chat_with_a_card(tmp_path)
    key = mode_scope._session_of(slot)
    # The press read its targets with this generation (``apply_all_chats``).
    seen = mode_scope._pick_gens(state).get(key, 0)
    assert await _press(state, "trust_reads") == 200
    assert mode_scope._pick_gens(state).get(key, 0) != seen


@pytest.mark.asyncio
async def test_a_teammates_card_pick_is_not_the_chats_own_pick(tmp_path) -> None:
    state = _make_state(tmp_path)
    slot = _ChatSlot(key="slot-1")
    state._slots["slot-1"] = slot
    state.sessions.set_approval_policy = MagicMock()
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    meta = json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    slot.register_approval("req-1", fut, slot.append("permission", "Tool", meta))
    # A teammate names the card it clicked (a strict native decide).
    body = {
        "action": "trust",
        "request_id": "req-1",
        "origin": "native",
        "request_mid": slot.approval_instance("req-1"),
    }
    with patch("kiro_crew.dashboard.chat_handlers._shared_crew_teammate", return_value=True):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/slot-1/approve", json=body)
            assert resp.status == 200, await resp.text()
    assert fut.result() == "approved" and slot._trust is True
    assert slot._mode_own_pick is False and slot._trust_owner_set is False
    assert slot in mode_scope.all_chats_targets(state)


@pytest.mark.asyncio
async def test_a_card_pick_that_settles_nothing_leaves_no_own_pick(tmp_path) -> None:
    state, slot, fut = _chat_with_a_card(tmp_path)
    with patch(
        "kiro_crew.shared_crew.decisions.resolve_slot_approval",
        return_value=MagicMock(applied=False, decision=None),
    ):
        await _press(state, "trust_reads")
    assert not fut.done()
    assert slot._mode_own_pick is False


def _recorded(monkeypatch, slot, attr: str, disk_ok: bool) -> list[bool]:
    """Stub the chats-record write: note what *slot* held when it ran, answer *disk_ok*."""
    from kiro_crew.dashboard import chat_trust_restart

    seen: list[bool] = []

    def _record(_state) -> bool:
        seen.append(getattr(slot, attr))
        return disk_ok

    monkeypatch.setattr(chat_trust_restart, "record_acknowledged", _record)
    return seen


def _not_saved(state) -> list[str]:
    return [c.args[2] for c in state.notify.call_args_list if c.args[:1] == ("safety",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("disk_ok", [True, False])
async def test_a_card_trust_is_on_disk_before_the_press_is_answered(
    tmp_path, monkeypatch, disk_ok: bool
) -> None:
    from kiro_crew import kept_grants

    state, slot, fut = _chat_with_a_card(tmp_path)
    state.notify = MagicMock()
    seen = _recorded(monkeypatch, slot, "_trust", disk_ok)
    assert await _press(state, "trust") == 200
    # Written while the chat held the Trust; a refused write is reported, not refused.
    assert seen == [True] and fut.result() == "approved" and slot._trust is True
    assert _not_saved(state) == ([] if disk_ok else [kept_grants.NOT_SAVED])


@pytest.mark.asyncio
@pytest.mark.parametrize("disk_ok", [True, False])
async def test_a_card_reads_is_on_disk_once_the_turn_takes_the_answer(
    tmp_path, monkeypatch, disk_ok: bool
) -> None:
    from chat_runner_coverage_helpers import (
        _answer_card,
        _complete,
        _drive,
        _permission,
        _runner_state,
        _set_stream,
        _slot,
    )

    from kiro_crew import kept_grants

    state, client = _runner_state(tmp_path)
    slot = _slot()
    state._slots[slot.key] = slot
    state.notify = MagicMock()
    seen = _recorded(monkeypatch, slot, "_trust_reads", disk_ok)
    _set_stream(client, [_permission(), _complete()])
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved_trust_reads")
    await _drive(state, slot)
    # Written while the chat held Reads; a refused write still approves the call.
    assert seen == [True] and slot._trust_reads is True
    client.approve_tool.assert_awaited_once_with("req-cov-1")
    assert _not_saved(state) == ([] if disk_ok else [kept_grants.NOT_SAVED])
