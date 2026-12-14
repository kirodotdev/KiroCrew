"""A person's steer into a running turn ends the session loop's approval hold.

An unanswered approval holds the session's loop until a person types into the
dashboard session (``docs/system-specs/modules/monitor-architecture.md``). A steer
starts no turn, so only the send itself can tell AutoNudge the person is back.

The steer must also leave the loop's timer alone: the turn's end arms the loop, and
a timer that end has already armed must stay. The slot reads as running from the
end hook until the end's queue hand-off clears ``slot.task``, the end of an
agent-started turn arms nothing, and the turn can end while the steer RPC is
suspended. These tests drive the real ``POST /api/chat`` and the Bot chat's
responsive steer against a real ``AutoNudgeService`` and read the loop and its
timer task directly. The loop's interval is long, so its timer only sleeps here.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_responsive_chat import _busy
from test_responsive_chat import fixture as responsive_fixture  # noqa: F401  (registers it)

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard import responsive_chat as rc

SLOT = "s1"


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture(autouse=True)
def _no_published_service_outlives_the_test():
    yield
    svc = _an.get_instance()
    if svc is None:
        return
    try:
        for task in list(getattr(svc, "_inflight_adds", ())):
            task.cancel()
        svc.stop()
    finally:
        _an._INSTANCE = None


@pytest.fixture
def _sel():
    with patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()):
        yield


@pytest.fixture
def svc(tmp_path_factory):
    return AutoNudgeService(base_dir=tmp_path_factory.mktemp("autonudge-store"))


async def _held_loop(svc: AutoNudgeService, slot_key: str = SLOT):
    """A started service with one loop on *slot_key*, held for an unanswered approval."""
    await svc.start()
    loop = await svc.add(slot_key=slot_key, message="check CI", idle_secs=3600)
    svc.notify_approval_stalled(slot_key)
    await asyncio.gather(*list(svc._inflight_adds))
    assert svc._loops[loop.id].approval_stalled is True
    return loop


def _busy_slot(state, steer):
    slot = state.get_or_create_slot(SLOT)
    slot._titled = True
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    slot._turn_user_sent = True
    client = MagicMock()
    client.supports_steer = True
    # The engine runs this turn's prompt: the probe a steer reads
    # (``chat_delivery_turn_probes._engine_has_no_prompt``) must say so plainly.
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(side_effect=steer)
    slot._acp_client = client
    return slot


def _prompt_returned(slot) -> None:
    """The engine has answered the turn's prompt, so a steer now reaches nothing."""
    slot._acp_client.has_active_turn = lambda: False


def _end_turn(svc: AutoNudgeService, slot) -> None:
    """The running turn ends with no successor: its end re-arms the loop."""
    _prompt_returned(slot)
    slot.task.done.return_value = True
    svc.notify_turn_complete(SLOT)


async def _post(state, body: dict, *, claims: dict | None = None) -> dict:
    app = _make_app(state)
    if claims:

        @web.middleware
        async def _claims(request, handler):
            request.update(claims)
            return await handler(request)

        app.middlewares.insert(0, _claims)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat", json={"slot": SLOT, "message": "hi", **body})
        return await resp.json()


async def _settle(svc: AutoNudgeService) -> None:
    await asyncio.gather(*list(svc._inflight_adds))


def _assert_kept(svc: AutoNudgeService, loop, armed) -> None:
    assert armed is not None, "the turn end armed no timer"
    assert svc._timers.get(loop.id) is armed
    assert not armed.done(), "the turn end's timer was cancelled"


async def _stop(svc: AutoNudgeService) -> None:
    timers = list(svc._timers.values())
    svc.stop()
    await asyncio.gather(*timers, *list(svc._inflight_adds), return_exceptions=True)


@pytest.fixture
def _state(tmp_path, monkeypatch, _sel):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._drain_parked_queues", AsyncMock())
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    return state


@pytest.mark.asyncio
async def test_a_persons_steer_releases_the_hold(_state, svc):
    loop = await _held_loop(svc)
    _busy_slot(_state, lambda *_a, **_k: True)

    resp = await _post(_state, {"steer": True})
    await _settle(svc)

    assert resp.get("steered") is True
    assert svc._loops[loop.id].approval_stalled is False
    assert svc._loops[loop.id].active is True
    await _stop(svc)


@pytest.mark.asyncio
async def test_a_turn_that_ends_during_the_steer_rpc_keeps_its_timer(_state, svc):
    loop = await _held_loop(svc)
    armed: list = []

    async def _steer(*_a, **_k):
        _end_turn(svc, slot)
        armed.append(svc._timers.get(loop.id))
        return True

    slot = _busy_slot(_state, _steer)

    await _post(_state, {"steer": True})
    await _settle(svc)

    _assert_kept(svc, loop, armed[0])
    await _stop(svc)


@pytest.mark.asyncio
async def test_a_steer_after_the_end_hook_ran_keeps_its_timer(_state, svc):
    """The end hook has armed the loop and the hand-off has begun, but ``slot.task``
    is not cleared yet, so the slot still reads as running."""
    loop = await _held_loop(svc)
    slot = _busy_slot(_state, lambda *_a, **_k: True)
    _prompt_returned(slot)
    svc.notify_turn_complete(SLOT)
    slot._deferred_steer_ended_gen = slot._turn_generation
    armed = svc._timers.get(loop.id)
    assert slot.turn_running

    resp = await _post(_state, {"steer": True})
    await _settle(svc)

    assert resp.get("queued") is True
    assert slot._acp_client.steer.await_count == 0
    _assert_kept(svc, loop, armed)
    await _stop(svc)


@pytest.mark.asyncio
async def test_a_steer_into_an_agent_started_turn_keeps_its_timer(_state, svc):
    """The previous turn's end armed the loop; the agent-started turn now running
    will arm nothing at its end."""
    loop = await _held_loop(svc)
    svc.notify_turn_complete(SLOT)
    armed = svc._timers.get(loop.id)
    slot = _busy_slot(_state, lambda *_a, **_k: True)
    slot._turn_agent_started = True

    resp = await _post(_state, {"steer": True})
    await _settle(svc)

    assert resp.get("steered") is True
    assert svc._loops[loop.id].approval_stalled is False
    _assert_kept(svc, loop, armed)
    await _stop(svc)


@pytest.mark.asyncio
async def test_a_turn_that_ends_while_auto_decides_keeps_its_timer(_state, svc, monkeypatch):
    """The turn ends during ``decided_message_handling`` and the drain starts nothing:
    the send queues, and the timer that turn's end armed stays."""
    loop = await _held_loop(svc)
    slot = _busy_slot(_state, lambda *_a, **_k: True)
    armed: list = []

    async def _decide(*_a, **_k):
        _end_turn(svc, slot)
        armed.append(svc._timers.get(loop.id))
        return False, None

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.decided_message_handling", _decide)

    resp = await _post(_state, {"steer": "auto"})
    await _settle(svc)

    assert resp.get("queued") is True
    assert slot._acp_client.steer.await_count == 0
    _assert_kept(svc, loop, armed[0])
    await _stop(svc)


@pytest.mark.asyncio
async def test_a_steer_without_the_dashboard_user_mark_is_not_the_person(_state, svc):
    """It reaches the steer and lands, but the request carries no dashboard-user
    mark (a loopback caller's shape), so the hold stays: only a dashboard user's own
    send proves the person is back."""
    loop = await _held_loop(svc)
    slot = _busy_slot(_state, lambda *_a, **_k: True)

    resp = await _post(_state, {"steer": True}, claims={"is_dashboard_user": False})
    await _settle(svc)

    assert resp.get("steered") is True
    assert slot._acp_client.steer.await_count == 1
    assert svc._loops[loop.id].approval_stalled is True
    await _stop(svc)


@pytest.mark.asyncio
async def test_a_responsive_steer_releases_the_hold_and_keeps_the_turn_ends_timer(
    responsive_fixture, svc, monkeypatch  # noqa: F811  (the shared fixture, by its name)
):
    """The Bot chat's steer-first path: the turn ends during the steer RPC."""
    state, slot, request, _cfg, _binding, claims = responsive_fixture
    claims["is_dashboard_user"] = True
    release = asyncio.Event()

    async def _grace_sleep(_delay):
        await release.wait()

    monkeypatch.setattr(rc, "_grace_sleep", _grace_sleep)
    loop = await _held_loop(svc, slot.key)
    _busy(slot)
    armed: list = []

    async def _steer(_message):
        svc.notify_turn_complete(slot.key)
        armed.append(svc._timers.get(loop.id))
        return True

    slot._acp_client = SimpleNamespace(
        awaiting_permission=False,
        has_active_turn=lambda: True,
        supports_steer=True,
        steer=_steer,
    )

    response = await rc.accept(request, slot, "Quick question", None)
    await _settle(svc)

    assert response.status == 200
    assert armed, "the responsive path did not steer"
    _assert_kept(svc, loop, armed[0])
    assert svc._loops[loop.id].approval_stalled is False
    grace = rc.turn_state(slot).grace
    if grace is not None:
        grace.cancel()
        await asyncio.gather(grace, return_exceptions=True)
    slot.task.cancel()
    await _stop(svc)
