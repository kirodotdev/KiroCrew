"""A Claude session's settings seed does not wait on the sensitive-path resolver pool.

``_write_claude_local_settings`` runs off the event loop (each caller hands it to
``asyncio.to_thread``) and resolves ``<work_dir>/.claude/settings.local.json`` itself
before it asks whether that path is sensitive. It asks
``security.is_sensitive_canonical_path``, which answers inline off the loop, so a
resolver child that misses its deadline, or a pool with no child free, cannot
withhold the seed, and with it Crew's MCP tools, as if the folder held a link or a
protected file. A path that resolves under a sensitive directory is still refused.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from claude_settings_tier_helpers import empty_claude_settings_tiers

import kiro_crew.security.paths as security_paths
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_claude_seed import _CLAUDE_WITHHELD_LINK, _claude_settings_usable
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.subprocess_pool import SubprocessPoolExecutor, SubprocessPoolTimeout

#: The two ways a resolution misses its budget: a child took the request and did not
#: answer in time, or no child was free to take it for the whole budget.
_MISSES = {
    "child-missed-deadline": lambda: SubprocessPoolTimeout(
        "child did not answer within the budget", child_syscall=None
    ),
    "no-child-free": TimeoutError,
}


@pytest.fixture(autouse=True)
def _empty_user_and_managed_tiers(tmp_path, _floor_monkeypatch):
    """The host's ``~/.claude`` must not decide the seed."""
    empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)


@pytest.fixture(params=sorted(_MISSES))
def every_resolution_misses(request, monkeypatch) -> list[int]:
    """Make every resolver request miss its budget; return the ops this thread sent."""
    caller = threading.get_ident()
    sent: list[int] = []
    miss = _MISSES[request.param]

    def missed(self, op, payload, timeout=None):
        if threading.get_ident() == caller:
            sent.append(op)
        raise miss()

    monkeypatch.setattr(SubprocessPoolExecutor, "call_op", missed)
    monkeypatch.setattr(security_paths, "_home_targets_cache", {})
    return sent


def _seeded(work_dir: Path) -> AcpClient:
    client = AcpClient(work_dir=work_dir, acp_backend=ACP_BACKEND_CLAUDE)
    client._write_claude_local_settings()
    return client


def _teardown(client: AcpClient) -> None:
    """The discard-then-reset pair every production caller runs."""
    asyncio.run(client._discard_claude_settings_seed())
    client._reset_state()


def test_the_path_check_asks_no_resolver_child(tmp_path, every_resolution_misses):
    assert _claude_settings_usable(tmp_path / ".claude" / "settings.local.json")
    assert every_resolution_misses == []


def test_the_seed_is_written_while_every_resolution_misses_its_budget(
    tmp_path, every_resolution_misses
):
    client = _seeded(tmp_path)
    try:
        assert (tmp_path / ".claude" / "settings.local.json").is_file()
        assert client._permission_surface_governed
        assert client._claude_tools_withheld_reason is None
    finally:
        _teardown(client)


def test_a_seed_path_under_a_sensitive_directory_is_still_refused(
    tmp_path, monkeypatch, every_resolution_misses
):
    home = tmp_path / "home"
    project = home / ".aws" / "project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert not _claude_settings_usable(project / ".claude" / "settings.local.json")
    assert every_resolution_misses == []
    client = _seeded(project)
    try:
        assert not (project / ".claude" / "settings.local.json").exists()
        assert not client._permission_surface_governed
        assert client._claude_tools_withheld_reason == _CLAUDE_WITHHELD_LINK
    finally:
        _teardown(client)
