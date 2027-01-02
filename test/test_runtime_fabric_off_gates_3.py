"""Main's answer with the runtime fabric off, for a third set of gated rows.

B12: a failed ``session/load`` is closed (``session/close``) in both states, as on main;
only with the fabric on is a close the engine did not confirm remembered for the next start.

B16: a followed board's ``crew_work`` row patch is sent at once with the fabric off,
as on main; with it on, one patch per row per ``CREW_WORK_COALESCE_SECONDS``.

Close bound: ``session/close`` waits ``_CLOSE_TIMEOUT`` (30 s) only with the fabric on;
off, it waits main's 5 s terminate bound. A lower patched bound holds in both.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp import abandoned_load_fabric
from kiro_crew.acp import runtime_session_registry as registry
from kiro_crew.acp.runtime import AcpRuntimeError
from kiro_crew.acp.types import ACP_BACKENDS_SESSION_EVICTION
from kiro_crew.dashboard import crew_work
from kiro_crew.dashboard.handlers import crew_log, crew_work_fabric


def _failing_handle(sid: str) -> MagicMock:
    handle = MagicMock()
    handle.session_id = sid
    handle.drain_init = AsyncMock(side_effect=AcpRuntimeError("readiness failed"))
    return handle


async def _failed_load(monkeypatch, backend: str, answer: Exception) -> tuple[MagicMock, list]:
    rt, _, _ = _make_runtime()
    rt._acp_backend = backend
    sent: list = []

    async def _fake_send(method, params, timeout=None):
        sent.append(method)
        raise answer

    unregister = MagicMock()
    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "unregister_session", unregister)
    with pytest.raises(AcpRuntimeError):
        await rt._wait_managed_mcp(
            _failing_handle("sid-a"), {"sessionId": "sid-a"}, "kirocrew", 1.0, 0
        )
    return unregister, sent


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", ["off", "on"])
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_SESSION_EVICTION))
async def test_b12_a_failed_load_is_closed_and_only_on_remembered(monkeypatch, backend, fabric):
    if fabric == "on":
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    remembered: list[str] = []
    monkeypatch.setattr(
        abandoned_load_fabric,
        "close_after_unconfirmed_close",
        lambda _rt, _key, sid: remembered.append(sid),
    )
    unregister, sent = await _failed_load(monkeypatch, backend, TimeoutError())
    assert sent == ["session/close"]
    unregister.assert_called_once_with("sid-a")
    assert remembered == (["sid-a"] if fabric == "on" else [])


def _crew_work_publisher(monkeypatch):
    state = MagicMock()
    state._slots = {"chat-7": object(), "chat-9": object()}
    state._has_legacy_slots_audience.return_value = False
    state._has_slot_patch_clients.return_value = True
    monkeypatch.setattr(crew_work, "summary_for_state", lambda slot, _state: {"open": 1})
    publisher = crew_log.CrewLogPublisher(state)
    timers: list = []
    loop = MagicMock()
    loop.call_soon_threadsafe.side_effect = lambda fn, *args: fn(*args)
    loop.call_later.side_effect = lambda delay, fn, *args: timers.append((delay, fn, args))
    publisher._loop = loop
    return publisher, state, timers


def _rows(state) -> list:
    return [call.args[0]["slots"][0]["key"] for call in state._send_slot_patch.call_args_list]


def test_b16_off_each_fold_change_sends_its_row_patch_at_once(monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    publisher, state, timers = _crew_work_publisher(monkeypatch)
    for slot in ("chat-7", "chat-9", "chat-7"):
        publisher.on_crew_work(slot)
    assert _rows(state) == ["chat-7", "chat-9", "chat-7"]
    assert timers == []


def test_b16_on_one_patch_per_row_when_the_window_ends(monkeypatch, runtime_fabric_on):
    publisher, state, timers = _crew_work_publisher(monkeypatch)
    for slot in ("chat-7", "chat-9", "chat-7"):
        publisher.on_crew_work(slot)
    assert _rows(state) == []
    assert [delay for delay, _fn, _args in timers] == [crew_work_fabric.CREW_WORK_COALESCE_SECONDS]
    _delay, fn, args = timers.pop()
    fn(*args)
    assert _rows(state) == ["chat-7", "chat-9"]


async def _close_timeout() -> float:
    rt, _, _ = _make_runtime()
    seen: list = []

    async def _send(method, params, timeout=None, **_kw):
        seen.append(timeout)
        return {}

    rt._send_and_await = _send
    assert await rt.evict_session("sid-a") is True
    (timeout,) = seen
    return timeout


@pytest.mark.asyncio
async def test_close_bound_off_is_mains_five_seconds(monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    assert await _close_timeout() == registry._TERMINATE_TIMEOUT == 5.0
    monkeypatch.setattr(registry, "_CLOSE_TIMEOUT", 1.0)
    assert await _close_timeout() == 1.0


@pytest.mark.asyncio
async def test_close_bound_on_is_thirty_seconds(monkeypatch, runtime_fabric_on):
    assert await _close_timeout() == registry._CLOSE_TIMEOUT == 30.0
    monkeypatch.setattr(registry, "_CLOSE_TIMEOUT", 1.0)
    assert await _close_timeout() == 1.0
