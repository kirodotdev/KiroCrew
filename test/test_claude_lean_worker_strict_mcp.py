"""A narrowed Claude Code worker runs with ``strictMcpConfig``.

With the Runtime Fabric on, a worker whose execution record carries an MCP selection
(a dispatched ``kirocrew-worker``, lean or named) runs only the servers the wire array
carries. Without the option Claude Code also starts every server in its own user
scope (``$CLAUDE_CONFIG_DIR/.claude.json``), which no conductor list shows. A plain
chat, a workflow step's bare selection, and every session with the switch off keep
the adapter's default, as on main.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import session_mcp
from kiro_crew.acp.client import AcpClient
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.edition_locks import runtime_fabric_on as fabric_is_on
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution

_WORKER = "dashboard:lean-worker"
_CORE = {"command": "/opt/kirocrew", "args": ["mcp-core"]}


@pytest.fixture(autouse=True)
def agents_dir(tmp_path, _floor_monkeypatch):
    """A kirocrew spec declaring kirocrew-core only."""
    monkeypatch = _floor_monkeypatch  # undone on its own (D11)
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", d)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(session_mcp, "managed_mcp_spec_entry", lambda name: None)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    spec = {"name": "kirocrew", "mcpServers": {"kirocrew-core": _CORE}, "tools": ["@kirocrew-core"]}
    (d / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")
    return d


def _bind(key: str, selection: Any, bare: bool = False) -> None:
    record = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "kirocrew",
        mcp_selection=selection,
        mcp_bare=bare,
    )
    bind_session_execution(key, record)


def _options(tmp_path, key: str) -> dict[str, Any]:
    """The envelope options a claude ``session/new`` sends, after its array's compose."""
    work_dir = tmp_path / key.replace(":", "-")  # one folder per session: no shared seed
    work_dir.mkdir()
    client = AcpClient(
        work_dir=work_dir, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=key
    )
    client._write_settings_seed()
    client._resolve_session_mcp_servers()
    return client._claude_session_meta()["claudeCode"]["options"]


@pytest.mark.parametrize("selection", [(), ("rf-test-stdio",)])
def test_on_a_narrowed_worker_is_strict(runtime_fabric_on, tmp_path, selection) -> None:
    assert fabric_is_on()
    _bind(_WORKER, selection)
    assert _options(tmp_path, _WORKER).get("strictMcpConfig") is True


def test_on_a_plain_chat_and_a_bare_step_keep_the_default(runtime_fabric_on, tmp_path) -> None:
    assert fabric_is_on()
    _bind("dashboard:plain-chat", None)
    assert "strictMcpConfig" not in _options(tmp_path, "dashboard:plain-chat")
    _bind("wf:step-1", ("kirocrew-core",), bare=True)
    assert "strictMcpConfig" not in _options(tmp_path, "wf:step-1")


def test_off_the_same_record_keeps_mains_envelope(tmp_path, monkeypatch) -> None:
    """An on run wrote the selection; with the switch off the record is ignored."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert not fabric_is_on()
    _bind(_WORKER, ())
    _bind("dashboard:plain-chat", None)
    worker = _options(tmp_path, _WORKER)
    assert "strictMcpConfig" not in worker
    assert worker.keys() == _options(tmp_path, "dashboard:plain-chat").keys()


def test_the_switch_is_read_when_the_envelope_is_built(tmp_path, monkeypatch) -> None:
    """Armed with the switch on, a client built later with it off sends main's envelope;
    a client composed with the switch off stores nothing."""
    from kiro_crew.acp.claude_strict_fabric import STRICT_ATTR

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _bind(_WORKER, ())
    work_dir = tmp_path / "armed"
    work_dir.mkdir()
    client = AcpClient(
        work_dir=work_dir, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=_WORKER
    )
    client._write_settings_seed()
    client._resolve_session_mcp_servers()
    assert client._claude_session_meta()["claudeCode"]["options"]["strictMcpConfig"] is True
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert "strictMcpConfig" not in client._claude_session_meta()["claudeCode"]["options"]
    off = AcpClient(
        work_dir=work_dir, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=_WORKER
    )
    off._resolve_session_mcp_servers()
    assert not hasattr(off, STRICT_ATTR)


def test_the_shared_runtime_hop_hands_the_scope_to_the_session_state(
    runtime_fabric_on, tmp_path, monkeypatch
) -> None:
    """On a shared claude process the envelope is built on the session's own state,
    which the mirror's projection hop gives the scope it read."""
    from kiro_crew.acp import runtime as setup
    from kiro_crew.acp import runtime_session_setup as setup_owner
    from kiro_crew.acp.claude_shared_session import ClaudeSharedSession
    from kiro_crew.acp.runtime import AcpRuntime

    assert fabric_is_on()
    _bind(_WORKER, ())
    handed = [{"name": "kirocrew-core"}, {"name": "kirocrew-work"}]
    projection = SimpleNamespace(
        params={"mcpServers": handed},
        denied_tools=frozenset(),
        hidden_tools=frozenset(),
        derived_spec_snapshot=None,
        agent_spec={"name": "kirocrew-worker"},
        zero_tools=False,
        builtin_tools=None,
    )
    mirror = SimpleNamespace(session_projection=lambda *a, **k: projection)
    monkeypatch.setattr(setup, "mirror_for", lambda backend: mirror)
    monkeypatch.setattr(setup, "injection_server_names", lambda *a, **k: frozenset())
    monkeypatch.setattr(setup, "pooled_session_servers", lambda *a, **k: [])
    monkeypatch.setattr(setup, "_ref_spec_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(setup_owner, "with_ipc_pickups", lambda servers, **k: servers)
    rt = AcpRuntime(work_dir=str(tmp_path), acp_backend=ACP_BACKEND_CLAUDE)

    async def _own(stubs, key, work_dir=""):
        return stubs, "tok"

    monkeypatch.setattr(rt, "_own_stub_session", _own)
    # Claude's own state type, the only one the hop writes the scope on; unbuilt.
    state = ClaudeSharedSession.__new__(ClaudeSharedSession)
    asyncio.run(
        rt._mirrored_session_mcp(
            "kirocrew-worker",
            work_dir=str(tmp_path),
            session_key=_WORKER,
            channel_id="c",
            harness_state=state,
        )
    )
    assert state._mcp_ref_scope[0] is not None and state._mcp_ref_scope[1] is False


def test_the_shared_session_envelope_follows_the_scope_the_hop_notes(
    runtime_fabric_on, tmp_path
) -> None:
    """``note_ref_scope`` (the runtime hop) arms the shared session's strict flag."""
    from kiro_crew.acp.claude_shared_session import ClaudeSharedSession
    from kiro_crew.acp.fabric_runtime_session_setup import note_ref_scope
    from kiro_crew.worker_mcp_selection import guard_scope

    for key, selection, bare, strict in [
        (_WORKER, (), False, True),
        ("dashboard:plain-chat", None, False, False),
        ("wf:step-1", ("kirocrew-core",), True, False),
    ]:
        _bind(key, selection, bare)
        (tmp_path / key.replace(":", "-")).mkdir()
        state = ClaudeSharedSession(
            work_dir=tmp_path / key.replace(":", "-"), model="", agent="kirocrew",
            session_key=key, channel_id="c",
        )  # fmt: skip
        state._spec_allowlists_adopted = True
        note_ref_scope(state, guard_scope(key))
        options = state._claude_session_meta()["claudeCode"]["options"]
        assert options.get("strictMcpConfig") is (True if strict else None)
