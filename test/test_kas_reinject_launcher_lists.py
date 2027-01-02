"""Lists the lazy launcher records after a start do not make a chat's servers restart.

The launcher's entry names the lists on record for it (``--gen``), none at a server's
first start. Once they are recorded the same entry names them, and a live session is
sent its servers again only when what it runs has changed.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.acp import kas_mcp_lazy_launch as launch
from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint


def _fingerprint(monkeypatch: pytest.MonkeyPatch, lists: str, command: str = "npx") -> str:
    monkeypatch.setattr(launch, "list_generation", lambda key: lists)
    entry: dict[str, Any] = {"name": "browser", "command": command, "args": ["browser-mcp"]}
    wrapped = launch.wrapped(entry, "session")
    assert wrapped["args"][wrapped["args"].index("--gen") + 1] == lists
    agent = {"mcpServers": {"browser": wrapped}}
    params = {"mcpServers": [wrapped], "_meta": {"kiro": {"customAgents": [agent]}}}
    return projection_fingerprint(params, "stub", projection=[agent])


@pytest.mark.usefixtures("runtime_fabric_on")
def test_lists_recorded_since_the_start_leave_the_fingerprint_alone(monkeypatch):
    first = _fingerprint(monkeypatch, "0")
    assert _fingerprint(monkeypatch, "a1b2c3") == first
    assert _fingerprint(monkeypatch, "0", command="uvx") != first
