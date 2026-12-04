"""The dashboard's Auto mode switch: a claude session in ``auto`` is moved to ``default``.

A claude session confirmed in ``auto`` (``_claude_confirmed_mode``) is offered a switch
that only turns off: ``selection-capabilities`` carries ``auto_mode: true`` only then,
and ``POST /auto-mode`` with ``{"enabled": false}`` sends ``session/set_mode``
``default`` while it holds the session's turn lease; the read then carries
``auto_mode: false`` until the session starts again. It never sends a mode that
approves calls on its own, keeps the session's request (``_permission_mode``), and a
later unasked call is attributed to no approver, not to Claude's classifier.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO
from kiro_crew.dashboard.chat import (
    api_chat_slot_auto_mode,
    api_chat_slot_selection_capabilities,
)
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class _Wire:
    """Records what the client sends; ``set_mode`` is answered once ``answer`` is set."""

    def __init__(self, client: AcpClient, *, refuse: bool = False) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.answer = asyncio.Event()
        self.answer.set()
        self.waiting = asyncio.Event()
        self.refuse = refuse
        self.stopped = 0
        client._send_request = self._send
        client._wait_for_response = self._wait
        client._claude_stop_session = self._stop

    async def _send(self, method: str, params: dict) -> int:
        self.sent.append((method, params))
        return len(self.sent)

    async def _wait(self, rid: int, **_kw) -> dict:
        self.waiting.set()
        await asyncio.wait_for(self.answer.wait(), FALLBACK_TIMEOUT_SECS)
        if self.refuse:
            raise AcpError("set_mode refused")
        return {}

    async def _stop(self, **_kw) -> None:
        self.stopped += 1

    def modes(self) -> list[str]:
        return [p["modeId"] for m, p in self.sent if m == "session/set_mode"]


def _claude(tmp_path, confirmed: str | None, *, refuse: bool = False) -> tuple[AcpClient, _Wire]:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, permission_mode="auto")
    client._session_id = "s-1"
    client._claude_confirmed_mode = confirmed
    return client, _Wire(client, refuse=refuse)


def _provider(client) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE)
    provider._client = client
    return provider


class _Lease:
    """The session manager's turn lease on one key: ``Semaphore(1)``, as a session holds."""

    def __init__(self) -> None:
        self.semaphore = asyncio.Semaphore(1)

    async def try_acquire(self, key: str) -> bool:
        if self.semaphore.locked():
            return False
        await self.semaphore.acquire()
        return True

    def release(self, key: str, **_kw) -> None:
        self.semaphore.release()


def _app(provider: AcpProvider, lease: _Lease | None = None) -> web.Application:
    slot = _ChatSlot("test")
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    state.sessions = MagicMock()
    state.sessions.get_provider = MagicMock(return_value=provider)
    lease = lease or _Lease()
    state.sessions.try_acquire = AsyncMock(side_effect=lease.try_acquire)
    state.sessions.release = MagicMock(side_effect=lease.release)
    state.sessions._fold_key = MagicMock(side_effect=lambda key: key)
    app = web.Application()
    app["state"] = state
    app.router.add_get(
        "/api/chat/slots/{slot}/selection-capabilities", api_chat_slot_selection_capabilities
    )
    app.router.add_post("/api/chat/slots/{slot}/auto-mode", api_chat_slot_auto_mode)
    return app


async def _caps(client: TestClient) -> dict:
    with (
        patch.object(AcpProvider, "supports_effort", return_value=False),
        patch("kiro_crew.dashboard.chat_handlers._own_models_field", AsyncMock(return_value={})),
    ):
        return await (await client.get("/api/chat/slots/test/selection-capabilities")).json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("confirmed", "offered"),
    [
        ("auto", True),
        ("default", False),
        ("acceptEdits", False),
        ("bypassPermissions", False),
        ("plan", False),
        (None, False),
    ],
)
async def test_the_switch_is_offered_only_while_the_session_is_confirmed_in_auto(
    tmp_path, confirmed, offered
):
    acp, wire = _claude(tmp_path, confirmed)
    async with TestClient(TestServer(_app(_provider(acp)))) as client:
        caps = await _caps(client)
        assert caps.get("auto_mode") is (True if offered else None)

        if not offered:
            resp = await client.post("/api/chat/slots/test/auto-mode", json={"enabled": False})
            assert resp.status == 409
            assert (await resp.json())["code"] == "auto_mode_not_offered"
    assert wire.sent == []


@pytest.mark.asyncio
async def test_another_harness_is_offered_no_switch():
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO)
    provider._client = MagicMock(backend=ACP_BACKEND_KIRO, acp_config_options=[])
    provider._client.has_active_turn = MagicMock(return_value=False)

    assert provider.auto_mode_enabled() is None
    assert await provider.leave_auto_mode() is None


@pytest.mark.asyncio
async def test_turning_it_off_moves_the_session_to_default_and_keeps_its_request(tmp_path):
    acp, wire = _claude(tmp_path, "auto")
    app = _app(_provider(acp))
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/test/auto-mode", json={"enabled": False})
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "auto_mode": False}
        # The switch stays in the picker, off, rather than dropping out of the read.
        assert (await _caps(client))["auto_mode"] is False

        # Turning it off again sends nothing and answers the same.
        resp = await client.post("/api/chat/slots/test/auto-mode", json={"enabled": False})
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "auto_mode": False}

    assert wire.modes() == ["default"]
    assert acp._claude_confirmed_mode == "default"
    assert acp._permission_mode == "auto"
    # A later call that runs unasked names no approver, not the classifier.
    assert acp._unasked_call_attribution("execute")["decided_by"] == "claude_unattributed"
    assert app["state"].sessions.try_acquire.await_count == 2
    app["state"].sessions.try_acquire.assert_awaited_with("dashboard:test")
    app["state"].sessions.release.assert_called_with("dashboard:test", wake_queue=True)


@pytest.mark.asyncio
async def test_a_session_start_clears_the_turned_off_switch(tmp_path):
    acp, _wire = _claude(tmp_path, "auto")
    provider = _provider(acp)
    assert await provider.leave_auto_mode() is False

    # A restart, resume or new conversation records its starting mode afresh.
    acp._track_claude_starting_mode({"modes": {"currentModeId": "default"}})
    assert provider.auto_mode_enabled() is None
    acp._track_claude_starting_mode({"modes": {"currentModeId": "auto"}})
    assert provider.auto_mode_enabled() is True


@pytest.mark.asyncio
async def test_turning_it_on_is_refused_and_sends_nothing(tmp_path):
    acp, wire = _claude(tmp_path, "auto")
    app = _app(_provider(acp))
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/test/auto-mode", json={"enabled": True})
        assert resp.status == 400
        assert (await resp.json())["code"] == "auto_mode_on_not_offered"
    assert wire.sent == []
    assert acp._claude_confirmed_mode == "auto"
    app["state"].sessions.try_acquire.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["turn", "lease"])
async def test_it_is_refused_while_a_turn_runs_and_sends_nothing(tmp_path, holder):
    acp, wire = _claude(tmp_path, "auto")
    lease = _Lease()
    if holder == "turn":
        acp.has_active_turn = MagicMock(return_value=True)
    else:
        # A channel turn takes the lease before its prompt is in flight.
        assert await lease.try_acquire("dashboard:test")
    async with TestClient(TestServer(_app(_provider(acp), lease))) as client:
        resp = await client.post("/api/chat/slots/test/auto-mode", json={"enabled": False})
        assert resp.status == 409
        assert (await resp.json())["code"] == "turn_in_flight"
    assert wire.sent == []
    assert acp._claude_confirmed_mode == "auto"


@pytest.mark.asyncio
async def test_a_turn_that_starts_during_the_move_waits_for_its_answer(tmp_path):
    acp, wire = _claude(tmp_path, "auto")
    wire.answer.clear()
    lease = _Lease()
    prompts: list[tuple[list[str], str | None]] = []

    async def _turn() -> None:
        # A message's turn claims the same lease before it prompts; what it prompts
        # after is what was sent and confirmed by then.
        async with lease.semaphore:
            prompts.append((wire.modes(), acp._claude_confirmed_mode))

    async with TestClient(TestServer(_app(_provider(acp), lease))) as client:
        move = asyncio.create_task(
            client.post("/api/chat/slots/test/auto-mode", json={"enabled": False})
        )
        await asyncio.wait_for(wire.waiting.wait(), FALLBACK_TIMEOUT_SECS)
        assert lease.semaphore.locked()
        turn = asyncio.create_task(_turn())

        # Without the lease the turn would run first and prompt with ``auto`` confirmed.
        wire.answer.set()
        resp = await asyncio.wait_for(move, FALLBACK_TIMEOUT_SECS)
        assert resp.status == 200
        await asyncio.wait_for(turn, FALLBACK_TIMEOUT_SECS)

    assert prompts == [(["default"], "default")]


@pytest.mark.asyncio
async def test_a_refused_move_stops_the_session_and_answers_502(tmp_path):
    acp, wire = _claude(tmp_path, "auto", refuse=True)
    app = _app(_provider(acp))
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/test/auto-mode", json={"enabled": False})
        assert resp.status == 502
        assert (await resp.json())["code"] == "auto_mode_refused"
    assert wire.modes() == ["default"]
    assert wire.stopped == 1
    assert acp.claude_auto_mode_turned_off() is False
    app["state"].sessions.release.assert_called_once_with("dashboard:test", wake_queue=True)
