"""A decision card's answer steered into an owner-typed turn ends its owner grant.

The card's words are the Bot's, not the owner's typing, so a ``monitor_watch`` the
turn asks for after such a steer records no owner credential grant
(``session_directive_apply``), and a steer the turn ends before taking is requeued
without the direct-owner mark. The owner's own typed steer keeps the mark.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _open,
    env,
)

from kiro_crew import autonudge_provider_trust as trust
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.dashboard.slot_queue_repository import DIRECT_OWNER_KEY

_WATCH = {
    "kind": "bitbucket_pull_request",
    "target": "https://bitbucket.org/acme/widgets/pull-requests/10",
    "objective": "review_ready",
    "cadence_secs": 60,
    "max_runtime_secs": 600,
    "max_agent_turns": 4,
    "max_tokens": 10_000,
    "max_provider_errors": 2,
    "wake_instructions": "Check CI.",
}


@web.middleware
async def _as_local_owner(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _owner_typed_turn_running(slot):
    """Mid-turn on an engine that takes a steer, the turn the owner typed."""
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = True
    client.awaiting_permission = False
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    slot._turn_direct_owner_sent = True


async def _steer(app, body):
    app.middlewares.insert(0, _as_local_owner)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=body)
        assert resp.status == 200
        assert (await resp.json()).get("steered") is True


async def _watch_grants(tmp_path, monkeypatch, slot) -> bool:
    monkeypatch.setattr(trust, "data_home", lambda: tmp_path)
    service = AutoNudgeService(base_dir=tmp_path / "autonudge")
    state = SimpleNamespace(
        _slots={slot.key: SimpleNamespace(workspace="default", is_closing=False)},
        sessions=None,
        channel_transports={},
    )
    try:
        with (
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch("kiro_crew.autonudge_authz.sel", return_value=MagicMock()),
        ):
            result = await apply_session_directive(
                state,
                slot,
                f"dashboard:{slot.key}",
                "monitor_watch",
                dict(_WATCH),
                producer_is_user_facing=True,
            )
        loop = service.get_by_slot(slot.key)
    finally:
        service.stop()
    assert "started" in result
    assert loop is not None and loop.monitor is not None
    return trust.is_monitor_owner_credentials_recorded(
        loop.id, loop.slot_key, loop.monitor.kind, loop.monitor.target
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True], ids=["card_answer", "owner_typed"])
async def test_a_steered_card_answer_ends_the_turns_owner_grant(
    env, tmp_path, monkeypatch, typed  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _owner_typed_turn_running(slot)
    body = (
        {"slot": slot.key, "message": "Go with B", "steer": True}
        if typed
        else _answer(slot, rec, steer=True)
    )
    await _steer(app, body)
    assert slot._turn_direct_owner_sent is typed
    assert await _watch_grants(tmp_path, monkeypatch, slot) is typed


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True], ids=["card_answer", "owner_typed"])
async def test_a_requeued_card_answer_steer_carries_no_direct_mark(env, typed):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _owner_typed_turn_running(slot)
    body = (
        {"slot": slot.key, "message": "Go with B", "steer": True}
        if typed
        else _answer(slot, rec, steer=True)
    )
    await _steer(app, body)
    # What the requeue reads, stored with the steer.
    (pending,) = slot._pending_steers
    assert slot._steer_direct_owner.get(pending) is typed
    chat_runner._requeue_unconsumed_steers(state, slot)
    (head,) = slot._queue
    assert (head.get(DIRECT_OWNER_KEY) is True) is typed


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True], ids=["card_answer", "owner_typed"])
async def test_a_queued_card_answer_carries_no_direct_mark(env, typed):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _owner_typed_turn_running(slot)
    body = {"slot": slot.key, "message": "Go with B"} if typed else _answer(slot, rec, steer=False)
    app.middlewares.insert(0, _as_local_owner)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=body)
        assert resp.status == 200
    (entry,) = slot._queue
    assert (entry.get(DIRECT_OWNER_KEY) is True) is typed
