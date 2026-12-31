"""Crew answers codex allow-once, even when a person chose Always allow.

codex's allow-always option for a command is ``accept_execpolicy_amendment``: codex
writes a prefix ``allow`` rule to ``$CODEX_HOME/rules``, and from then on every
command that rule covers runs in every session with no ``session/request_permission``,
so Crew's denied commands, floors and soft confirm never see it. For an MCP tool it
saves an ``approve`` mode to ``config.toml`` the same way. Crew keeps its own approval
memory, so the harness is answered once, as opencode and goose are.

The request is codex-acp's command approval as captured live
(``test/fixtures/acp_frames/codex/session-live.jsonl``).
"""

from __future__ import annotations

import json

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime, _register

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    EVENT_PERMISSION_REQUEST,
    AcpEvent,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend, sent",
    [(ACP_BACKEND_CODEX, "allow_once"), (ACP_BACKEND_KAS, "accept_execpolicy_amendment")],
)
async def test_an_always_allow_reaches_codex_as_allow_once(backend, sent):
    rt, _, proc = _make_runtime()
    rt._acp_backend = backend
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle._permission_options[42] = {"once": "allow_once", "always": "accept_execpolicy_amendment"}
    handle._permission_gate_events[42] = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=42,
        title="Run command",
        offered_allow={"once": "allow_once", "always": "accept_execpolicy_amendment"},
    )
    assert await handle.approve_tool(42, option_id="allow_always") is True
    answer = json.loads(proc.stdin.write.call_args.args[0].decode())
    assert answer["result"]["outcome"]["optionId"] == sent
