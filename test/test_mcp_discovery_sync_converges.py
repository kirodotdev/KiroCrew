"""MCP discovery: a server the rebuild already wrote is not offered for sync again.

``sync_discovered_servers`` runs ``install_agent`` and then returns what
``discover_servers_to_sync`` flagged. That list becomes the ``synced`` count and
``servers`` list of ``POST /api/mcp/sync``, the ``mcp_synced`` of
``POST /api/sessions/restart``, the sidecar registration and the audit row. Once a
rebuild has written a server, the next discovery pass must agree with what it wrote:
otherwise the same unchanged server is reported as diverged on every sync.

``env.emit_env`` finds a declared PATH under any spelling (``spec_path_key``),
writes it expanded under canonical ``PATH`` (an empty one too) and drops the other
spellings, so discovery compares a declared PATH the same way. Each install test
drives the real ``install_agent`` merge and then the real discovery over the agent
file it wrote. Pure file I/O, no process, no clock: it counts the same on Windows.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp_discovery_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _passthrough_sandbox,
    _stub_remote_probe_ssrf_vet,
)
from mcp_merge_helpers import bundled_defaults, mcp_merge_env

from conftest import host_abs
from kiro_crew import mcp_discovery
from kiro_crew.agent import install_agent
from kiro_crew.env import spec_env_path

# Spelled for the host (conftest.host_abs): a fragment that fails ``os.path.isabs`` is
# dropped by the expansion, so a bare ``/opt/shims`` on Windows from Python 3.13 would
# expand like any other value and the PATH under test would stop telling edits apart.
_SHIMS, _OTHER = host_abs("opt", "shims"), host_abs("opt", "other")


def _flagged_after_rebuild(tmp_path: Path, monkeypatch, kiro_servers: dict) -> tuple[list, dict]:
    """Rebuild once from *kiro_servers*; the names discovery still flags, and the entries."""
    cfg_dir = bundled_defaults(tmp_path)
    with mcp_merge_env(tmp_path, cfg_dir, cc_servers={}, kiro_servers=kiro_servers) as kiro_mcp:
        written = install_agent()
        # Discovery reads the agent file the rebuild just wrote and the same source.
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: written.parent)
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (kiro_mcp,))
        agent_servers = json.loads(written.read_text(encoding="utf-8"))["mcpServers"]
        flagged = [s.name for s in mcp_discovery.discover_servers_to_sync()]
    return flagged, agent_servers


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"Path": _SHIMS, "TOKEN_FILE": "/t"}, id="Path"),
        pytest.param({"path": _SHIMS, "TOKEN_FILE": "/t"}, id="path"),
        pytest.param({"PATH": ""}, id="empty-PATH"),
        pytest.param({"PATH": _SHIMS, "Path": _OTHER}, id="PATH-and-Path"),
        pytest.param({"PATH": _SHIMS}, id="PATH-control"),
    ],
)
def test_a_path_written_by_emit_env_is_not_re_synced(tmp_path, monkeypatch, env) -> None:
    """Every spelling ``emit_env`` folds into one canonical ``PATH`` converges.

    The agent entry holds only ``PATH`` (expanded, never ``""``), so a source
    spelled ``Path``/``path``, an empty ``PATH`` or a ``PATH``+``Path`` pair must be
    compared with it as an upper-case ``PATH`` is, or the unchanged server is
    flagged on every sync.
    """
    flagged, agent_servers = _flagged_after_rebuild(
        tmp_path, monkeypatch, {"srv": {"command": "srv", "env": env}}
    )
    emitted = agent_servers["srv"]["env"]
    assert [k for k in emitted if k.upper() == "PATH"] == ["PATH"]
    assert emitted["PATH"] != ""
    assert flagged == []


def test_an_edited_windows_spelled_path_is_still_flagged(tmp_path, monkeypatch) -> None:
    """The fix must not hide a real edit made under the Windows spelling."""
    flagged, _ = _flagged_after_rebuild(
        tmp_path, monkeypatch, {"srv": {"command": "srv", "env": {"Path": _SHIMS}}}
    )
    assert flagged == []
    with patch.object(
        mcp_discovery,
        "_load_mcp_json",
        lambda: {"srv": {"command": "srv", "env": {"Path": _OTHER}}},
    ):
        assert [s.name for s in mcp_discovery.discover_servers_to_sync()] == ["srv"]


def test_a_home_reference_in_a_windows_spelled_path_is_expanded(monkeypatch, tmp_path) -> None:
    """``${HOME}`` under ``Path`` is expanded before the compare, as under ``PATH``."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    agent_env = {"PATH": spec_env_path(f"{home}/shims")}
    assert mcp_discovery._envs_agree(agent_env, {"Path": "${HOME}/shims"})
    assert not mcp_discovery._envs_agree(agent_env, {"Path": "${HOME}/other"})


@pytest.mark.parametrize("key", ["PATH", "Path"])
def test_a_non_string_path_keeps_the_exact_compare(key) -> None:
    """``emit_env`` passes a non-string PATH through untouched, spelling included."""
    assert mcp_discovery._envs_agree({key: 5}, {key: 5})
    assert not mcp_discovery._envs_agree({"PATH": spec_env_path(_SHIMS)}, {key: 5})
