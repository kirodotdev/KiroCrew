"""A stub's per-tool grant reaches kiro-cli sessions, and no other harness.

The rewriter writes ``--granted-tools`` on the stub of a server the agent spec's ``tools``
grants one tool at a time (``test_mcp_gateway_stub_tools_grant.py``). kiro-cli narrows a
server the spec declares itself to those tools, so its stub lists them too. A mirrored
host and pi mount a server ``tools`` names WHOLE (``src/kiro_crew/docs/agent-spec-fields.md``,
"``tools`` travels, but only at server granularity"), so each is handed the stub without
the grant (``session_servers.whole_server_stubs``) and lists what it listed before. So is
KAS: every agent of a KAS chat reaches the session's one stub, and KAS narrows each agent
to its own ``tools`` itself.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Callable, Optional
from unittest.mock import patch

import acp_pi_backend_helpers
import pytest
from acp_pi_backend_helpers import _PiLaunchRig
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _by_name, _write_spec
from codex_session_mcp_helpers import _CODEX_1_11_CAPS

from kiro_crew.acp import client as client_mod
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp.client import AcpClient, ClaudeAcpClient
from kiro_crew.acp.harness import pi as pi_mod
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.mcp_gateway import session_servers, stub
from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, encode_target_args
from kiro_crew.mcp_gateway.rewriter import _injectable_settings_servers, _rewrite_single_spec

pytestmark = pytest.mark.xdist_group("mcp_gateway")

# The shared autouse fixture, bound here by name so pytest registers it for this module.
_no_ambient_pi_env = acp_pi_backend_helpers._no_ambient_pi_env


def _granted_stub(tmp_path: Path, tools: list[str]) -> dict[str, Any]:
    """The session element of ``srv``'s stub, as the rewriter and the overlay read shape it."""
    spec = {
        "name": "kirocrew",
        "mcpServers": {"srv": {"command": sys.executable, "args": ["srv.py", "a", "b", "c"]}},
        "tools": tools,
    }
    new_spec, _ = _rewrite_single_spec(
        spec,
        stubs_dir=tmp_path / "stubs",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=frozenset({"srv"}),
        inject_servers=_injectable_settings_servers({}, frozenset({"srv"})),
    )
    element = session_servers._acp_server_entry("srv", new_spec["mcpServers"]["srv"], "chan-1")
    assert element is not None
    return element


def _flags(element: dict[str, Any]) -> dict[str, Any]:
    flags = stub.read_stub_flags(element["args"])
    assert flags is not None, "the stub's own parser must read the element"
    return vars(flags)


def _grant(element: dict[str, Any]) -> Optional[str]:
    return _flags(element).get("granted_tools")


def _whole_server_stubs() -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    helper = getattr(session_servers, "whole_server_stubs", None)
    assert helper is not None, "a harness that mounts a server whole needs the grant taken off"
    return helper


def test_only_the_grant_is_taken_off(tmp_path: Path) -> None:
    element = _granted_stub(tmp_path, ["@srv/a"])
    before = json.loads(json.dumps(element))
    assert _grant(element) == '["a"]'
    [whole] = _whole_server_stubs()([element])
    assert _grant(whole) is None
    assert {k: v for k, v in _flags(whole).items() if k != "granted_tools"} == {
        k: v for k, v in _flags(element).items() if k != "granted_tools"
    }
    assert {k: v for k, v in whole.items() if k != "args"} == {
        k: v for k, v in element.items() if k != "args"
    }
    # The caller's element is a cached array's: copied, never changed.
    assert element == before


def test_an_element_without_a_grant_passes_through_as_it_is(tmp_path: Path) -> None:
    whole = _granted_stub(tmp_path, ["@srv"])
    assert _grant(whole) is None
    own = {"name": "own", "command": "/bin/own", "args": ["--granted-tools", '["x"]']}
    unreadable = {
        "name": "bad",
        "command": sys.executable,
        "args": ["-m", "kiro_crew.mcp_gateway.stub", f"{STUB_FLAGS_FLAG}=%%%"],
    }
    entries = [whole, own, unreadable]
    out = _whole_server_stubs()(entries)
    assert all(a is b for a, b in zip(out, entries, strict=True))


def test_a_grant_in_its_own_envelope_or_spelled_out_is_taken_off() -> None:
    head = ["-m", "kiro_crew.mcp_gateway.stub"]
    element = {
        "name": "srv",
        "command": sys.executable,
        "args": [
            *head,
            "--server",
            "srv",
            f"{STUB_FLAGS_FLAG}={encode_target_args(['--granted-tools', '[\"a\"]'])}",
            '--granted-tools=["a"]',
            STUB_FLAGS_FLAG,
            encode_target_args(["--channel-id", "chan-1"]),
        ],
    }
    [whole] = _whole_server_stubs()([element])
    assert whole["args"] == [
        *head,
        "--server",
        "srv",
        STUB_FLAGS_FLAG,
        encode_target_args(["--channel-id", "chan-1"]),
    ]


def test_a_kiro_session_keeps_the_grant(tmp_path: Path, monkeypatch) -> None:
    element = _granted_stub(tmp_path, ["@srv/a"])
    monkeypatch.setattr(client_mod, "pooled_session_servers", lambda *a, **k: [dict(element)])
    client = AcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_KIRO, mcp_gateway_overlay="x"
    )
    [placed] = client._pooled_mcp_servers()
    assert _grant(placed) == '["a"]'


def test_a_claude_session_gets_the_stub_without_the_grant(
    tmp_path: Path, agents_dir: Path, monkeypatch
) -> None:
    element = _granted_stub(tmp_path, ["@srv/a"])
    _write_spec(agents_dir, servers={"srv": {"command": "/bin/srv"}}, tools=["@srv/a"])
    monkeypatch.setattr(client_mod, "injection_server_names", lambda _o, _a, **_k: {"srv"})
    monkeypatch.setattr(client_mod, "pooled_session_servers", lambda *a, **k: [dict(element)])
    client = ClaudeAcpClient(
        work_dir=tmp_path,
        agent="kirocrew",
        acp_backend=ACP_BACKEND_CLAUDE,
        mcp_gateway_overlay=str(tmp_path),
    )
    client._write_claude_local_settings()
    placed = _by_name(client._session_mcp_servers())["srv"]
    assert placed["command"] == element["command"]
    assert _grant(placed) is None


def test_a_mirrored_runtime_session_gets_the_stub_without_the_grant(
    tmp_path: Path, agents_dir: Path, monkeypatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home-unset"))
    element = _granted_stub(tmp_path, ["@srv/a"])
    _write_spec(agents_dir, servers={"srv": {"command": "/bin/srv"}}, tools=["@srv/a"])
    rt = AcpRuntime(work_dir=str(tmp_path), acp_backend=ACP_BACKEND_CODEX)
    rt._initialized = True
    rt._mcp_gateway_overlay = str(tmp_path)
    rt._agent_capabilities = {"mcpCapabilities": dict(_CODEX_1_11_CAPS)}
    with (
        patch.object(acp_runtime, "pooled_session_servers", lambda *a, **k: [dict(element)]),
        patch.object(acp_runtime, "injection_server_names", lambda *a, **k: frozenset({"srv"})),
    ):
        out = asyncio.run(
            rt._mirrored_session_mcp(
                "kirocrew", work_dir=str(tmp_path), session_key="s-owner", channel_id="c-1"
            )
        )
    assert out is not None
    placed = _by_name(out.servers)["srv"]
    assert placed["command"] == element["command"]
    assert _grant(placed) is None


@pytest.mark.parametrize(
    ("backend", "grant"),
    [(ACP_BACKEND_KAS, None), (ACP_BACKEND_KIRO, '["a"]')],
    ids=["kas", "kiro"],
)
def test_the_runtime_takes_the_grant_off_for_kas_only(
    tmp_path: Path, agents_dir: Path, monkeypatch, backend: str, grant: Optional[str]
) -> None:
    element = _granted_stub(tmp_path, ["@srv/a"])
    assert _grant(element) == '["a"]'
    _write_spec(agents_dir, servers={"srv": {"command": "/bin/srv"}}, tools=["@srv/a"])
    monkeypatch.setattr(acp_runtime, "pooled_session_servers", lambda *a, **k: [dict(element)])
    servers, _spec, _mcp_json, _dropped = acp_runtime._pooled_session_servers_and_ref_spec(
        str(tmp_path), "kirocrew", backend, tmp_path / "w"
    )
    [placed] = servers
    assert placed["command"] == element["command"]
    assert _grant(placed) == grant


def test_pi_gets_the_stub_without_the_grant(tmp_path: Path, monkeypatch) -> None:
    element = _granted_stub(tmp_path, ["@srv/a"])
    rig = _PiLaunchRig(monkeypatch, tmp_path)
    monkeypatch.setattr(rig.client, "_pooled_mcp_servers", lambda: [dict(element)])
    handed: list[list[dict[str, Any]]] = []
    real = pi_mod.pi_mcp_handoff_payload

    def _payload(elements, *args, **kwargs):
        handed.append(list(elements))
        return real(elements, *args, **kwargs)

    monkeypatch.setattr(pi_mod, "pi_mcp_handoff_payload", _payload)
    rig.run()
    [elements] = handed
    placed = _by_name(elements)["srv"]
    assert placed["command"] == element["command"]
    assert _grant(placed) is None
