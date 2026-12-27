"""A mode pick while the startup restore still brings chats back is refused.

Chats are listed as they come back, but their kept modes return only when the
restore ends (``chat_trust_restart.restore_or_report``). Until then every dashboard
pick route answers 409 ``chats_loading`` and changes nothing
(``mode_scope.refuse_while_restoring``). Turning YOLO off is never held back, and a
pick the route refuses anyway keeps that refusal and its audit.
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
    from kiro_crew import approval_mode_policy, safety_override
    from kiro_crew.dashboard import chat_yolo

    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_handlers, "cron_slot_creator", AsyncMock(return_value=""))
    monkeypatch.setattr(chat_handlers, "cron_mode_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(mode_scope, "_owner_only", lambda _request, _code, **_kw: None)
    monkeypatch.setattr(chat_handlers, "yolo_policy_permits", lambda: True)
    monkeypatch.setattr(chat_handlers, "session_mode_permitted", lambda _mode: True)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _mode: True)
    monkeypatch.setattr(safety_override, "yolo_policy_permits", lambda: True)
    monkeypatch.setattr(chat_yolo, "pick_refused_off", lambda: False)
    monkeypatch.setattr(chat_handlers, "approve_for_me_permitted", lambda: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_offered_on", lambda _slot: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_profile_binds", lambda *_a: False)
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)
    monkeypatch.setattr(
        slot_effort,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )


def _app(state: SimpleNamespace, *, caller_app: str = "") -> web.Application:
    @web.middleware
    async def _as_caller(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["app"] = caller_app
        return await handler(request)

    app = web.Application(middlewares=[_as_caller])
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


def _chat_state(restoring: bool) -> MagicMock:
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

    state = MagicMock()
    state.mode_picks_held = restoring
    state._slots = {SLOT: _ChatSlot(SLOT)}
    state.sessions.get_provider = MagicMock(return_value=None)
    state._approve_for_me_keys = set()
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_approve_for_me_while_chats_are_restoring_changes_nothing(_gates, enabled) -> None:
    state = _chat_state(restoring=True)
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            f"/api/chat/slots/{SLOT}/approve-for-me", json={"enabled": enabled}
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "chats_loading"
    assert state._approve_for_me_keys == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,body,caller_app,forbid",
    [
        ("/api/chat/mode", {"mode": "yolo", "slot": SLOT}, "some-app", None),
        (
            "/api/chat/mode",
            {"mode": "trust", "slot": SLOT},
            "",
            "chat_handlers.session_mode_permitted",
        ),
        (
            f"/api/chat/slots/{SLOT}/approve-for-me",
            {"enabled": True},
            "",
            "chat_handlers.approve_for_me_permitted",
        ),
        (
            "/api/chat/all-chats-mode",
            {"mode": "trust"},
            "",
            "approval_mode_policy.session_mode_permitted",
        ),
        ("/api/chat/yolo-scope", {"scope": "chat"}, "", "safety_override.yolo_policy_permits"),
    ],
)
async def test_a_forbidden_pick_keeps_its_own_refusal_while_chats_are_restoring(
    _gates, monkeypatch, url, body, caller_app, forbid
) -> None:
    from kiro_crew import approval_mode_policy, safety_override

    owners = {
        "chat_handlers": chat_handlers,
        "approval_mode_policy": approval_mode_policy,
        "safety_override": safety_override,
    }
    if forbid is not None:
        owner, name = forbid.split(".")
        monkeypatch.setattr(owners[owner], name, lambda *_a: False)
    async with TestClient(TestServer(_app(_chat_state(True), caller_app=caller_app))) as client:
        resp = await client.post(url, json=body)
        assert resp.status == 403, await resp.text()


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
