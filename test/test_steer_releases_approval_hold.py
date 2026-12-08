"""A person's steer into a running turn releases the loop's approval hold.

An unanswered tool approval HOLDS a prompt loop bound to the session: it fires no
cycle until a person answers an approval, types into the dashboard session or
presses fire, or a new dashboard turn starts there
(``docs/system-specs/modules/monitor-architecture.md``, "An unanswered tool
approval HOLDS a prompt loop"). The approval usually times out while the cycle's
turn keeps working, so a person who comes back and types into that still-running
turn sends a steer (the composer's default busy action). The steer reaches no new
turn start, so only the send itself can release the hold, as the immediate send
and the Bot chat's responsive steer already do (``notify_user_input(human=True)``).

Each test counts: loops still held after the send, and cycles the loop fires
after the turn ends. Nothing here waits on a clock: the loop's idle sleep is
replaced (``firing.sleep_until_cycle``) only after the HTTP part, and every wait is
on a task or a signal.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import firing
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SLOT = "s1"


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture(autouse=True)
def _sel():
    with patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()):
        yield


@pytest.fixture
def store_dir(tmp_path_factory):
    # Session-owned, as in test_autonudge_approval_stall.py: a late write on the
    # store's thread must not re-create a removed per-test tmp_path.
    return tmp_path_factory.mktemp("autonudge-store")


@pytest_asyncio.fixture
async def svc(store_dir):
    service = AutoNudgeService(base_dir=store_dir)
    try:
        yield service
    finally:
        timers = list(service._timers.values())
        inflight = list(getattr(service, "_inflight_adds", ()) or ())
        try:
            service.stop()
        finally:
            _an._INSTANCE = None
        if timers or inflight:
            await asyncio.gather(*timers, *inflight, return_exceptions=True)


async def _held_loop(svc: AutoNudgeService, fired: list[NudgeLoop]) -> NudgeLoop:
    """A started service with one loop on SLOT, held for an unanswered approval."""

    async def on_fire(loop: NudgeLoop) -> bool:
        fired.append(loop)
        return True

    await svc.start()
    loop = await svc.add(slot_key=SLOT, message="check CI", idle_secs=600)
    svc._on_fire = on_fire
    # The cycle's turn is running: no idle timer of its own is pending.
    svc._cancel_timer(loop.id)
    svc.notify_approval_stalled(SLOT)
    await asyncio.wait_for(asyncio.gather(*list(svc._inflight_adds)), timeout=FALLBACK_TIMEOUT_SECS)
    assert svc._loops[loop.id].approval_stalled is True
    return loop


def _running_turn_with_steer(state):
    """SLOT with a running turn whose kiro-cli takes a steer."""
    slot = state.get_or_create_slot(SLOT)
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    return slot, client


async def _settle(svc: AutoNudgeService) -> None:
    inflight = list(svc._inflight_adds)
    if inflight:
        await asyncio.wait_for(asyncio.gather(*inflight), timeout=FALLBACK_TIMEOUT_SECS)


def _held_count(svc: AutoNudgeService) -> int:
    return sum(1 for loop in svc._loops.values() if loop.approval_stalled)


async def _end_turn_and_tick(svc: AutoNudgeService, loop: NudgeLoop, monkeypatch) -> None:
    """End the turn, then run the loop's next tick at once."""

    async def _no_idle_wait(_svc, _loop, _delay):
        return None

    # Only now, after the HTTP part: the loop's idle wait, through its own seam.
    monkeypatch.setattr(firing, "sleep_until_cycle", _no_idle_wait)
    svc.notify_turn_complete(SLOT)
    timer = svc._timers.get(loop.id)
    if timer is not None:
        await asyncio.wait_for(asyncio.gather(timer, return_exceptions=True), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_a_steer_into_the_running_turn_releases_the_hold(tmp_path, monkeypatch, svc):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    fired: list[NudgeLoop] = []
    loop = await _held_loop(svc, fired)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    _slot, client = _running_turn_with_steer(state)
    assert svc._loops[loop.id].approval_stalled is True

    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post(
            "/api/chat",
            json={"slot": SLOT, "message": "skip that call and carry on", "steer": True},
        )
        body = await resp.json()
    assert resp.status == 200 and body.get("steered") is True, body
    assert client.steer.await_count == 1
    await _settle(svc)

    assert _held_count(svc) == 0, "the person typed into the session, so the loop is not held"


@pytest.mark.asyncio
async def test_after_a_steer_the_loop_fires_its_next_cycle(tmp_path, monkeypatch, svc):
    """The wake the person expects: the turn they steered ends and the loop runs again."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    fired: list[NudgeLoop] = []
    loop = await _held_loop(svc, fired)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    _running_turn_with_steer(state)

    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post(
            "/api/chat", json={"slot": SLOT, "message": "you may run it now", "steer": True}
        )
        assert (await resp.json()).get("steered") is True
    await _settle(svc)
    await _end_turn_and_tick(svc, loop, monkeypatch)

    assert len(fired) == 1, f"cycles fired after the steered turn ended: {len(fired)}"


@pytest.mark.asyncio
async def test_a_turn_that_ends_during_the_steer_keeps_its_rearm(tmp_path, monkeypatch, svc):
    """The turn takes the steer and ends before the RPC returns: its end's re-arm stands."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    fired: list[NudgeLoop] = []
    loop = await _held_loop(svc, fired)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    _slot, client = _running_turn_with_steer(state)

    async def _steer_then_turn_ends(*_args, **_kwargs):
        svc.notify_turn_complete(SLOT)
        return True

    client.steer = AsyncMock(side_effect=_steer_then_turn_ends)

    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post(
            "/api/chat", json={"slot": SLOT, "message": "go ahead", "steer": True}
        )
        assert (await resp.json()).get("steered") is True
    await _settle(svc)

    assert _held_count(svc) == 0
    timer = svc._timers.get(loop.id)
    assert timer is not None and not timer.done(), "the ended turn's re-arm was cancelled"


@pytest.mark.asyncio
async def test_an_immediate_send_releases_the_hold(tmp_path, monkeypatch, svc):
    """The sibling path the steer should match (passes before and after the fix)."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._maybe_auto_title", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", AsyncMock())
    fired: list[NudgeLoop] = []
    await _held_loop(svc, fired)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.get_or_create_slot(SLOT)

    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post("/api/chat?ws=1", json={"slot": SLOT, "message": "carry on"})
        assert resp.status == 200, await resp.text()
    await _settle(svc)

    assert _held_count(svc) == 0
