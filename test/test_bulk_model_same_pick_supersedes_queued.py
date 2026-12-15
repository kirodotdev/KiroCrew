"""A bulk model pick a slot already runs still overtakes a Bot's queued model pick.

POST /api/chat/slots/model answers such a slot ``unchanged``. The person has
still chosen this model for every chat after the Bot queued its
``session_set_model`` pick, exactly as a same-value pick on the single-slot
route is a choice (``switch_slot_model`` bumps the pick generation there), so
the queued pick must yield at the next turn start
(``apply_pending_model_pick``'s generation fence) instead of moving the chat
off the model the person just picked.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.providers.acp import AcpProvider

OPUS = "claude-opus-4.8"
SONNET = "claude-sonnet-4.6"


def _app(state) -> web.Application:
    from kiro_crew.dashboard.chat import api_chat_slot_model, api_chat_slots_model

    @web.middleware
    async def dashboard_auth_marker(request, handler):
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[dashboard_auth_marker])
    app["state"] = state
    app.router.add_post("/api/chat/slots/model", api_chat_slots_model)
    app.router.add_post("/api/chat/slots/{slot}/model", api_chat_slot_model)
    return app


async def _post(state, path: str, body: dict) -> tuple[int, dict]:
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(path, json=body)
        return resp.status, await resp.json()


def _state_with_queued_bot_pick(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    state.sessions.reset = AsyncMock()
    provider = MagicMock(spec=AcpProvider)
    provider.has_active_turn.return_value = False
    state.sessions.get_provider = MagicMock(return_value=provider)
    state.push_slots_update = MagicMock()
    slot = state.get_or_create_slot("a", model=OPUS)
    caller = state.get_or_create_slot("caller", model=OPUS)
    return state, slot, caller


async def _queue_bot_pick(state, slot, caller) -> None:
    answer = await sc.set_model_target(
        state,
        caller_session_key=slot_history_key(caller),
        target=slot.key,
        model=SONNET,
    )
    assert answer.get("pending") is True
    assert slot._pending_model_pick is not None


@pytest.mark.asyncio
async def test_a_bulk_pick_of_the_model_a_slot_runs_overtakes_a_queued_bot_pick(
    tmp_path, monkeypatch
):
    state, slot, caller = _state_with_queued_bot_pick(tmp_path, monkeypatch)
    await _queue_bot_pick(state, slot, caller)

    status, data = await _post(state, "/api/chat/slots/model", {"model": OPUS})

    assert status == 200
    assert "a" in data["unchanged"]
    # The next turn start: the Bot's older pick must yield to the person's.
    assert sc.apply_pending_model_pick(state, slot) is False
    assert slot.model == OPUS


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", ["_active_fallback_model", "_refusal_fallback_primary"])
async def test_a_slot_a_fallback_serves_keeps_its_pick_generation(tmp_path, monkeypatch, fallback):
    """The fallback restore reads the generation, so a bulk same-model pick leaves it."""
    state, slot, _caller = _state_with_queued_bot_pick(tmp_path, monkeypatch)
    setattr(slot, fallback, SONNET if fallback == "_active_fallback_model" else OPUS)
    gen_before = slot._model_pick_gen

    status, data = await _post(state, "/api/chat/slots/model", {"model": OPUS})

    assert status == 200
    assert "a" in data["unchanged"]
    assert slot._model_pick_gen == gen_before


@pytest.mark.asyncio
async def test_the_single_slot_same_value_pick_already_overtakes_it(tmp_path, monkeypatch):
    """The single-slot route the bulk route now matches; this already passes on main."""
    state, slot, caller = _state_with_queued_bot_pick(tmp_path, monkeypatch)
    await _queue_bot_pick(state, slot, caller)

    status, data = await _post(state, "/api/chat/slots/a/model", {"model": OPUS})

    assert status == 200
    assert data["model"] == OPUS
    assert sc.apply_pending_model_pick(state, slot) is False
    assert slot.model == OPUS
