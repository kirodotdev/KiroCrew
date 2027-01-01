"""What a session on the shared claude-agent-acp process knows of that process's launch.

The size refusal (``_refuse_settings_past_arg_limit``) asks two things about the process
that will start the session's CLI: whether it names the CLI, and which adapter version it
runs. Both are the process's, read when it was launched, not the session's or the disk's.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from claude_settings_tier_helpers import empty_claude_settings_tiers

from kiro_crew.acp.claude_shared_session import ClaudeSharedSession
from kiro_crew.acp.client_claude_session import _claude_adapter_version
from kiro_crew.acp.harness import SpawnContext
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE


@pytest.fixture(autouse=True)
def _claude_settings_tiers(tmp_path, _floor_monkeypatch):
    empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)


@pytest.fixture
def harness(monkeypatch):
    async def _argv() -> list[str]:
        return ["/opt/bin/claude-agent-acp"]

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", _argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    return harness_for(ACP_BACKEND_CLAUDE)


async def _prepared(
    harness: Any, work_dir: Path, options: dict[str, Any] | None = None
) -> ClaudeSharedSession:
    return await harness.prepare_session(
        work_dir=work_dir,
        agent="kirocrew",
        model="",
        session_key="dashboard:one",
        channel_id="",
        memory_mode="persistent",
        options=options,
    )


@pytest.mark.parametrize("named", [True, False])
def test_each_session_knows_whether_the_process_names_the_cli(
    harness, tmp_path, monkeypatch, named
):
    """Its settings' size refusal depends on it: an old adapter puts the settings on
    the command line of a CLI the process names."""
    monkeypatch.setattr(claude_mod, "_resolve_claude_code_executable", lambda: None)
    monkeypatch.setattr(claude_mod, "_sdk_bundles_native_binary", lambda _argv: True)
    harness.apply_spawn_env({"CLAUDE_CODE_EXECUTABLE": "/opt/claude"} if named else {})
    state = asyncio.run(_prepared(harness, tmp_path))
    asyncio.run(harness.adopt_session_spec(state, None))
    harness.session_meta(state, [], zero_tools=False, stub_token="tok-1")
    assert state._claude_cli_named is named
    asyncio.run(harness.end_session(state))


@pytest.mark.parametrize(
    ("running", "launched", "judged"),
    [("0.113.0", "", "0.113.0"), ("", "0.113.0", "0.113.0"), ("", "", "")],
    ids=["reported", "unreported", "unknown"],
)
def test_a_session_is_judged_on_the_running_adapter_not_the_upgraded_package(
    harness, tmp_path, monkeypatch, running, launched, judged
):
    """The shared process goes on running the adapter it started with."""
    installed = [launched]
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: installed[0])
    ctx = SpawnContext(
        agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path, session=None
    )
    plan = asyncio.run(harness.resolve_spawn(ctx))
    monkeypatch.setitem(claude_mod._claude_adapter_handshake_versions, tuple(plan.argv), "0.114.0")
    installed[0] = "0.115.0"  # the package is upgraded while the process runs
    state = asyncio.run(_prepared(harness, tmp_path, {"agent_version": running}))
    assert _claude_adapter_version(state) == judged
    asyncio.run(harness.end_session(state))
