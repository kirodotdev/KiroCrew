"""A session/load that fails after the engine loaded it frees the engine's copy.

Left resident, the engine keeps owning the session's execution and refuses a prompt
from any other engine ("This session is loaded in another program"). The close is
``session/close`` (``evict_session``), which keeps the stored record for a later
resume; KAS's delete verb would not. Only a host in ``ACP_BACKENDS_SESSION_EVICTION``
is closed, and only with the runtime fabric on; any other host, and every host with
it off (main's answer, ``test_runtime_fabric_off_gates_3.py``), keeps the local
unregister.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp import abandoned_load_fabric
from kiro_crew.acp.mcp_reattempt import SandboxRuleRefusal
from kiro_crew.acp.runtime import AcpRuntimeError, AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKENDS_SESSION_EVICTION,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_LOAD,
)

_MCP_FAILED = (
    "KAS managed MCP initialization failed: kirocrew-core: failed "
    "(MCP server 'kirocrew-core' connection timed out after 60000ms)"
)


async def _kas_agents(agent, *, member_dispatch=False, crew_panel=False, session_key="", **_kw):
    from kiro_crew.acp.harness import SessionExtras

    return SessionExtras(
        custom_agents=[
            {
                "id": agent,
                "prompt": "p",
                "tools": ["@kirocrew-core"],
                "mcpServers": {"kirocrew-core": {"command": "kc", "args": ["mcp-core"]}},
            }
        ]
    )


@pytest.mark.asyncio
async def test_a_kas_load_whose_mcp_init_failed_is_closed_and_keeps_its_record(
    monkeypatch, runtime_fabric_on
):
    """The whole load: the engine answered, Crew's server never came up."""
    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KAS

    async def _fake_send(method, params, timeout=None):
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    # As the real close does, it ends the session's registration too.
    evict = AsyncMock(side_effect=lambda sid: rt.unregister_session(sid) or True)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_kas_custom_agents", _kas_agents)
    monkeypatch.setattr(rt, "evict_session", evict)
    monkeypatch.setattr(rt, "terminate_session", terminate)
    monkeypatch.setattr(
        AcpSessionHandle, "wait_mcp_ready", AsyncMock(side_effect=AcpRuntimeError(_MCP_FAILED))
    )

    with pytest.raises(AcpRuntimeError, match="KAS managed MCP initialization failed"):
        await rt.load_session("", "sid-mcp", cwd="/work", agent="kirocrew", session_key="k")

    evict.assert_awaited_once_with("sid-mcp")
    # Never the delete verb: the conversation stays loadable.
    terminate.assert_not_awaited()


def _failing_handle(sid: str, exc: BaseException) -> MagicMock:
    handle = MagicMock()
    handle.session_id = sid
    handle._session_key = "dashboard:a"
    handle.drain_init = AsyncMock(side_effect=exc)
    return handle


async def _run_arm(rt, params: dict, exc: BaseException) -> None:
    # No managed server is required, so the arm is reached through the init drain.
    await rt._wait_managed_mcp(_failing_handle("sid-a", exc), params, "kirocrew", 1.0, 0)


@pytest.mark.asyncio
async def test_a_cancelled_load_is_closed_and_the_cancel_still_propagates(
    monkeypatch, runtime_fabric_on
):
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    evict = AsyncMock(return_value=True)
    monkeypatch.setattr(rt, "evict_session", evict)

    with pytest.raises(asyncio.CancelledError):
        await _run_arm(rt, {"sessionId": "sid-a"}, asyncio.CancelledError())

    evict.assert_awaited_once_with("sid-a")


@pytest.mark.asyncio
async def test_an_unconfirmed_close_still_unregisters_and_is_not_retried(
    monkeypatch, runtime_fabric_on
):
    """The engine does not answer the close in time: one request, local unregister."""
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._session_queues["sid-a"] = asyncio.Queue()
    sent: list[str] = []
    kept: list[tuple[str, str]] = []
    monkeypatch.setattr(
        abandoned_load_fabric,
        "close_after_unconfirmed_close",
        lambda _rt, key, sid: kept.append((key, sid)),
    )

    async def _fake_send(method, params, timeout=None):
        sent.append(method)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)

    with pytest.raises(AcpRuntimeError):
        await _run_arm(rt, {"sessionId": "sid-a"}, AcpRuntimeError(_MCP_FAILED))

    assert sent == [METHOD_SESSION_CLOSE]
    assert "sid-a" not in rt._session_queues
    assert "sid-a" in rt._unconfirmed_teardowns
    # The chat's next start is sent back to the engine that may still hold its session.
    assert kept == [("dashboard:a", "sid-a")]


@pytest.mark.asyncio
async def test_a_failed_session_new_is_still_terminated(monkeypatch):
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    evict = AsyncMock(return_value=True)
    terminate = AsyncMock(return_value=True)
    monkeypatch.setattr(rt, "evict_session", evict)
    monkeypatch.setattr(rt, "terminate_session", terminate)

    with pytest.raises(AcpRuntimeError):
        await _run_arm(rt, {"cwd": "/work"}, AcpRuntimeError(_MCP_FAILED))

    terminate.assert_awaited_once_with("sid-a")
    evict.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE])
async def test_a_sandbox_rule_refusal_is_closed_on_any_host_as_before(monkeypatch, backend):
    rt, _, _ = _make_runtime()
    rt._acp_backend = backend
    evict = AsyncMock(return_value=True)
    unregister = MagicMock()
    monkeypatch.setattr(rt, "evict_session", evict)
    monkeypatch.setattr(rt, "unregister_session", unregister)

    with pytest.raises(SandboxRuleRefusal):
        await _run_arm(rt, {"sessionId": "sid-a"}, SandboxRuleRefusal(_MCP_FAILED))

    evict.assert_awaited_once_with("sid-a")


@pytest.mark.asyncio
async def test_a_host_without_a_proved_close_keeps_the_local_unregister(monkeypatch):
    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_SESSION_EVICTION
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_CLAUDE
    evict = AsyncMock(return_value=True)
    terminate = AsyncMock(return_value=True)
    unregister = MagicMock()
    monkeypatch.setattr(rt, "evict_session", evict)
    monkeypatch.setattr(rt, "terminate_session", terminate)
    monkeypatch.setattr(rt, "unregister_session", unregister)

    with pytest.raises(AcpRuntimeError):
        await _run_arm(rt, {"sessionId": "sid-a"}, AcpRuntimeError(_MCP_FAILED))

    unregister.assert_called_once_with("sid-a")
    evict.assert_not_awaited()
    terminate.assert_not_awaited()
