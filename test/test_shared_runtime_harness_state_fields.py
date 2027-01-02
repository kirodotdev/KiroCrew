"""A session start or load on a shared runtime writes no field another harness's state lacks.

The mirrored MCP step hands the worker's server scope to Claude's per-session client,
the one state that reads it. Goose's and DeepSeek's states are slotted, so a write of
that field on them failed every create and load, with the runtime fabric off as well.
Codex keeps no per-session state, so it never reaches that step with one.
"""

from __future__ import annotations

import asyncio

import pytest
from test_deepseek_shared_runtime import _deepseek_runtime
from test_deepseek_shared_runtime import _Plane as _DeepseekPlane
from test_goose_shared_runtime import _goose_runtime, _modes
from test_goose_shared_runtime import _Plane as _GoosePlane

from kiro_crew.acp.harness import deepseek as deepseek_mod
from kiro_crew.acp.harness import goose as goose_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX


@pytest.fixture(params=["off", "on"])
def fabric(request) -> str:
    if request.param == "on":
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


def _runtime(name: str, tmp_path):
    if name == "deepseek":
        return _deepseek_runtime(_DeepseekPlane(), tmp_path), deepseek_mod._DeepseekSession
    plane = _GoosePlane({"sessionId": "s-1", "modes": _modes("approve")})
    return _goose_runtime(plane), goose_mod._GooseSession


@pytest.mark.parametrize("name", ["deepseek", "goose"])
def test_a_create_and_a_load_on_a_shared_runtime_write_no_undeclared_field(name, tmp_path, fabric):
    from kiro_crew.edition_locks import runtime_fabric_on

    assert runtime_fabric_on() is (fabric == "on")
    rt, state_type = _runtime(name, tmp_path)
    created = asyncio.run(rt.create_session(cwd=str(tmp_path), agent="kirocrew"))
    rt._can_load_session = True
    loaded = asyncio.run(rt.load_session("", "s-7", cwd=str(tmp_path), agent="kirocrew"))

    for sid in (created.session_id, loaded.session_id):
        state = rt._session_harness_states[sid]
        assert isinstance(state, state_type)  # the fabric may add to a state, never replace it
        assert not hasattr(state, "_mcp_ref_scope")


def test_codex_keeps_no_per_session_state():
    assert harness_for(ACP_BACKEND_CODEX).per_session_state is False
