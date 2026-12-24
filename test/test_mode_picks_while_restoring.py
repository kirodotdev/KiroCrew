"""A mode pick while the startup restore still brings chats back is refused.

Chats are listed as they come back, but their kept modes return only when the
restore ends (``chat_trust_restart.restore_or_report``). Until then every dashboard
pick route answers 409 ``chats_loading`` and changes nothing
(``mode_scope.refuse_while_restoring``). Turning YOLO off is never held back.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import chat_handlers, mode_scope
from kiro_crew.dashboard.chat_api import slot_approval, slot_effort

SLOT = "slot-1"


def _state(restoring: bool) -> SimpleNamespace:
    slot = SimpleNamespace(key=SLOT)
    return SimpleNamespace(mode_picks_held=restoring, _slots={SLOT: slot})


@pytest.fixture
def _gates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_handlers, "cron_slot_creator", AsyncMock(return_value=""))
    monkeypatch.setattr(chat_handlers, "cron_mode_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(mode_scope, "_owner_only", lambda _request, _code: None)


def _app(state: SimpleNamespace) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/mode", slot_approval.api_chat_mode)
    app.router.add_post(
        "/api/chat/slots/{slot}/approve-for-me", slot_effort.api_chat_slot_approve_for_me
    )
    app.router.add_post("/api/chat/all-chats-mode", mode_scope.api_all_chats_mode)
    app.router.add_post("/api/chat/yolo-scope", mode_scope.api_yolo_scope)
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,body",
    [
        ("/api/chat/mode", {"mode": "trust", "slot": SLOT}),
        ("/api/chat/mode", {"mode": "normal", "slot": SLOT}),
        ("/api/chat/mode", {"mode": "yolo", "slot": SLOT}),
        (f"/api/chat/slots/{SLOT}/approve-for-me", {"enabled": True}),
        (f"/api/chat/slots/{SLOT}/approve-for-me", {"enabled": False}),
        ("/api/chat/all-chats-mode", {"mode": "trust", "slot": SLOT}),
        ("/api/chat/all-chats-mode", {"mode": "off", "slot": SLOT}),
        ("/api/chat/yolo-scope", {"scope": "chat"}),
        ("/api/chat/yolo-scope", {"scope": "gateway"}),
    ],
)
async def test_a_pick_while_chats_are_restoring_changes_nothing(_gates, url, body) -> None:
    async with TestClient(TestServer(_app(_state(restoring=True)))) as client:
        resp = await client.post(url, json=body)
        assert resp.status == 409
        assert (await resp.json())["code"] == "chats_loading"


@pytest.mark.asyncio
async def test_yolo_can_be_turned_off_while_chats_are_restoring(_gates, monkeypatch) -> None:
    turn = AsyncMock(return_value="")
    monkeypatch.setattr(mode_scope, "set_yolo_scope", turn)
    async with TestClient(TestServer(_app(_state(restoring=True)))) as client:
        resp = await client.post("/api/chat/yolo-scope", json={"scope": "off"})
        assert resp.status == 200, await resp.text()
    turn.assert_awaited_once()


def test_no_refusal_once_the_restore_is_over() -> None:
    assert mode_scope.refuse_while_restoring(_state(restoring=False)) is None
    assert mode_scope.refuse_while_restoring(MagicMock(spec=[])) is None
    assert mode_scope.refuse_while_restoring(MagicMock()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["trust_reads", "trust"])
async def test_a_card_trust_while_chats_are_restoring_leaves_the_card_open(
    tmp_path, action: str
) -> None:
    from test_security_modes_card_picks import _chat_with_a_card, _press

    state, slot, fut = _chat_with_a_card(tmp_path)
    state.mode_picks_held = True
    assert await _press(state, action) == 409
    # The card still waits, and the chat's mode is as it was.
    assert not fut.done()
    assert (slot._trust, slot._trust_reads) == (False, False)
    state.mode_picks_held = False
    assert await _press(state, action) == 200


def test_the_hold_starts_with_the_restore() -> None:
    from kiro_crew.dashboard.state import DashboardState

    state = DashboardState.__new__(DashboardState)
    state.push_slots_update = MagicMock()  # type: ignore[method-assign]
    assert state.mode_picks_held is False
    state.begin_slot_list_rebuild()
    assert state.mode_picks_held is True
