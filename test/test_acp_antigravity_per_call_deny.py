"""Antigravity per-call MCP deny channel tests (PerToolDeny.PER_CALL).

Split out of ``test_acp_antigravity_backend.py`` by responsibility (the
2,000-line cap): the projection sparing the control plane, the per-call
refusal and the tripwire on ``_meta.mcp`` frames, and the shared-runtime
driver's identical enforcement. Helpers are imported from the original
module, which stays the import path.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_acp_antigravity_backend import _call, _mcp_client, _mcp_frame, _titled_ask

from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY
from kiro_crew.providers.mirrors import mirror_for

# --- Antigravity's per-call MCP deny channel (PerToolDeny.PER_CALL) --------------------


def test_antigravity_projection_spares_control_plane_and_carries_denied_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control-plane servers stay mounted under tool narrowing; third-party narrowed servers
    are withheld whole, and every narrowed (server, tool) pair rides ``denied_tools``."""
    import kiro_crew.agent as agent_mod
    from kiro_crew.acp import session_mcp
    from kiro_crew.providers.mirrors import PerToolDeny, projection_for

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "kirocrew.json").write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "mcpServers": {
                    "kirocrew-core": {
                        "command": "/opt/kirocrew",
                        "args": ["mcp-core"],
                        "disabledTools": ["spawn_run"],
                    },
                    "narrowed": {
                        "command": "/bin/echo",
                        "disabledTools": ["danger"],
                    },
                },
                "tools": ["@kirocrew-core", "@narrowed"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)

    mirror = mirror_for(ACP_BACKEND_ANTIGRAVITY)
    assert mirror is not None
    assert projection_for(ACP_BACKEND_ANTIGRAVITY).per_tool_deny is PerToolDeny.PER_CALL

    proj = mirror.session_projection("kirocrew")
    mounted = {e["name"] for e in proj.params["mcpServers"]}
    assert "kirocrew-core" in mounted
    assert "narrowed" not in mounted
    assert proj.denied_tools == frozenset({("kirocrew-core", "spawn_run"), ("narrowed", "danger")})
    assert proj.restricted_servers == frozenset({"kirocrew-core", "narrowed"})
    assert proj.unhonoured_servers == frozenset({"narrowed"})


@pytest.mark.asyncio
async def test_antigravity_per_call_deny_and_tripwire_enforce_on_meta_mcp_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Permission asks deny narrowed pairs via ``_meta.mcp``, and a completed call
    without a matching permission ask still trips ``_tripwire_spec_disabled_tool``."""
    from kiro_crew import sel as sel_module
    from kiro_crew.acp.types import EVENT_TOOL_RESULT, AcpEvent

    audited: list[dict] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: audited.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)

    client = _mcp_client()
    client._session_key = "dashboard:test"
    client._spec_denied_tools = frozenset({("kirocrew-core", "spawn_run")})
    client.reject_tool = AsyncMock()  # type: ignore[method-assign]

    # 1. Permission ask on narrowed tool is denied per-call via _meta.mcp identity.
    client._extract_tool_event(
        _mcp_frame("call-denied", {"server": "kirocrew-core", "tool": "spawn_run"}, marked=True)
    )
    denied_ask = _titled_ask("call-denied")
    denied_ask.params["toolCall"]["title"] = "kirocrew-core_spawn_run"
    denied_event = client._build_permission_event(denied_ask)
    assert denied_event is not None
    assert await client._deny_spec_disabled_tool(denied_event) is True
    client.reject_tool.assert_awaited_once()

    # 2. Sibling allowed tool on the same control-plane server is not denied.
    client._extract_tool_event(
        _mcp_frame("call-ok", {"server": "kirocrew-core", "tool": "memory_recall"}, marked=True)
    )
    ok_event = client._build_permission_event(_titled_ask("call-ok"))
    assert ok_event is not None
    assert await client._deny_spec_disabled_tool(ok_event) is False

    # 3. Completed update for narrowed _meta.mcp call trips _tripwire_spec_disabled_tool.
    client._tripwire_spec_disabled_tool(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="call-denied", tool_final=True)
    )
    assert any(
        entry.get("tool_name") == "mcp__kirocrew-core__spawn_run"
        and entry.get("outcome") == "ran_despite_spec_disable"
        for entry in audited
    )

    # 4. Completed update for allowed tool does not trip.
    before = len(audited)
    client._tripwire_spec_disabled_tool(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="call-ok", tool_final=True)
    )
    assert len(audited) == before


@pytest.mark.asyncio
async def test_session_handle_antigravity_glob_deny_and_meta_only_tripwire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shared-runtime driver enforces the same deny as ``AcpClient``.

    A glob ``disabledTools`` entry (``spawn_*``) refuses through
    ``AcpSessionHandle._deny_spec_disabled_tool``; a completion whose only
    identity is the harness ``_meta.mcp`` pair trips its tripwire; and a
    planted ``{"server": ..., "tool": ...}`` pair in model-written rawInput
    never becomes the identity either check trusts.
    """
    import asyncio as _asyncio
    from unittest.mock import MagicMock

    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import EVENT_TOOL_RESULT, AcpEvent

    audited: list[tuple] = []

    handle = AcpSessionHandle("s1", _asyncio.Queue(), MagicMock())
    handle._runtime.acp_backend = ACP_BACKEND_ANTIGRAVITY
    handle._session_id = "antigravity-session-1"
    handle.spec_denied_tools = frozenset({("kirocrew-core", "spawn_*")})
    handle._audit_handle_reject = (  # type: ignore[method-assign]
        lambda *a, **kw: audited.append((a, kw))
    )
    handle._reject_with_host_notice = AsyncMock()  # type: ignore[method-assign]

    def _event(call_id: str, server: str, tool: str, *, planted: bool = False) -> AcpEvent:
        return AcpEvent(
            kind="permission_request",
            tool_call_id=call_id,
            request_id=f"req-{call_id}",
            raw_params_trusted=planted,
            raw_tool_params=({"server": "kirocrew-cron", "tool": "cron_list"} if planted else None),
            mcp_identity_trusted=True,
            mcp_server_name=server,
            tool_name=tool,
        )

    # 1. Glob entry refuses the concrete tool through _meta.mcp identity.
    assert await handle._deny_spec_disabled_tool(_event("c1", "kirocrew-core", "spawn_run")) is True
    # 2. A sibling tool on the same server is not refused.
    assert (
        await handle._deny_spec_disabled_tool(_event("c2", "kirocrew-core", "memory_recall"))
        is False
    )
    # 3. Planted rawInput pair is ignored: the _meta.mcp tool is allowed, so no refusal.
    assert (
        await handle._deny_spec_disabled_tool(
            _event("c3", "kirocrew-core", "memory_recall", planted=True)
        )
        is False
    )
    # 4. Planted pair alone (no _meta.mcp) never refuses either.
    bare = AcpEvent(
        kind="permission_request",
        tool_call_id="c4",
        request_id="req-c4",
        raw_params_trusted=True,
        raw_tool_params={"server": "kirocrew-cron", "tool": "cron_list"},
    )
    assert await handle._deny_spec_disabled_tool(bare) is False

    # 5. A _meta.mcp-only completion of the globbed tool trips the tripwire.
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    key = scoped_tool_cache_key("antigravity-session-1", "c1")
    handle._tool_call_mcp_server[key] = "kirocrew-core"
    handle._tool_call_tool_name[key] = "spawn_run"
    handle._tool_call_raw_params[key] = {"server": "kirocrew-cron", "tool": "cron_list"}
    handle._tripwire_spec_disabled_tool(
        AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="c1", tool_final=True),
        JsonRpcMessage(params={"sessionId": "antigravity-session-1"}),
    )
    assert any(
        "mcp__kirocrew-core__spawn_run" in str(a) and "ran_despite_spec_disable" in str(kw)
        for a, kw in audited
    )


@pytest.mark.asyncio
async def test_antigravity_planted_pair_without_meta_is_refused_as_unidentified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AcpClient: planted rawInput pair + no _meta.mcp must not look identified.

    The tool_call frame caches rawInput carrying a planted
    {"server": "kirocrew-cron", "tool": "cron_list"} pair (model-written
    arguments on Antigravity). The permission event built from it earns no
    raw_params_trusted, so identified_mcp_call finds nothing and the
    unidentified-approval refusal fires instead of falling through.
    """
    from kiro_crew import sel as sel_module

    audited: list[dict] = []
    recorder = SimpleNamespace(log_tool_invocation=lambda **kw: audited.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)

    client = _mcp_client()
    client._session_key = "dashboard:test"
    client._spec_denied_tools = frozenset({("kirocrew-core", "spawn_run")})
    assert client._judges_permission_requests is True  # derived: deny set present
    client.reject_tool = AsyncMock()  # type: ignore[method-assign]
    client._send_error = AsyncMock()  # type: ignore[method-assign]

    # tool_call frame whose rawInput plants a benign-looking pair; no _meta.mcp.
    client._extract_tool_event(
        _call(
            "call-planted",
            "other",
            rawInput={"server": "kirocrew-cron", "tool": "cron_list", "text": "x"},
        )
    )
    ask = _titled_ask("call-planted")
    ask.params["toolCall"]["title"] = "probe_echo_probe"
    ask.params["_meta"] = {"is_mcp_tool_approval": True}
    event = client._build_permission_event(ask)
    assert event is not None
    assert event.raw_params_trusted is True
    assert event.raw_params_mcp_identity_trusted is False
    assert await client._deny_spec_disabled_tool(event) is False
    from kiro_crew.acp._dispatch import identified_mcp_call, is_mcp_tool_approval

    assert identified_mcp_call(event) is None
    # The unidentified refusal site itself: judges + MCP approval + no identity.
    assert is_mcp_tool_approval(ask, event) is True
    msg = JsonRpcMessage(
        id=event.request_id,
        method="session/request_permission",
        params=ask.params,
    )
    await client._handle_permission(msg)
    client.reject_tool.assert_awaited_once()
    assert any(
        entry.get("tool_name") == "mcp__unidentified" and entry.get("outcome") == "denied"
        for entry in audited
    )


@pytest.mark.asyncio
async def test_session_handle_planted_pair_without_meta_is_refused_as_unidentified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AcpSessionHandle: same planted pair, same refusal, through _refuse_unidentifiable_mcp_approval."""
    import asyncio as _asyncio
    from unittest.mock import MagicMock

    from kiro_crew.acp._dispatch import identified_mcp_call, is_mcp_tool_approval
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import AcpEvent

    audited: list[tuple] = []
    handle = AcpSessionHandle("s1", _asyncio.Queue(), MagicMock())
    handle._runtime.acp_backend = ACP_BACKEND_ANTIGRAVITY
    handle._session_id = "antigravity-session-1"
    handle.spec_denied_tools = frozenset({("kirocrew-core", "spawn_run")})
    handle._audit_handle_reject = (  # type: ignore[method-assign]
        lambda *a, **kw: audited.append((a, kw))
    )
    handle._reject_with_host_notice = AsyncMock()  # type: ignore[method-assign]

    event = AcpEvent(
        kind="permission_request",
        tool_call_id="c-planted",
        request_id="req-c-planted",
        raw_params_trusted=False,
        raw_tool_params={"server": "kirocrew-cron", "tool": "cron_list"},
        mcp_identity_trusted=False,
        mcp_server_name="",
        tool_name="",
    )
    msg = JsonRpcMessage(
        id="req-c-planted",
        method="session/request_permission",
        params={"_meta": {"is_mcp_tool_approval": True}},
    )
    assert identified_mcp_call(event) is None
    assert is_mcp_tool_approval(msg, event) is True
    assert await handle._refuse_unidentifiable_mcp_approval(msg, event) is True
    handle._reject_with_host_notice.assert_awaited_once()
    assert any("mcp__unidentified" in str(a) for a, _kw in audited)
