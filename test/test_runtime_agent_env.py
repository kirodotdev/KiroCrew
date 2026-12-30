"""Every agent spawn names its agent in ``KIROCREW_RUNTIME_AGENT``, on the claude paths too."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

import acp_launch_capture as capture_mod
import pytest
from claude_settings_tier_helpers import empty_claude_settings_tiers

from kiro_crew.acp.claude_shared_session import ClaudeSharedSession
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness.claude import ClaudeLaunch
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.constants import KIROCREW_RUNTIME_AGENT_ENV


@pytest.fixture
def harness(tmp_path, _floor_monkeypatch, monkeypatch):
    empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)

    async def _argv() -> list[str]:
        return ["/opt/bin/claude-agent-acp"]

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", _argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    return harness_for(ACP_BACKEND_CLAUDE)


def test_a_claude_session_that_owns_its_process_names_its_agent(tmp_path: Path) -> None:
    added = capture_mod.capture(ACP_BACKEND_CLAUDE, tmp_path)["env_added"]
    assert added[KIROCREW_RUNTIME_AGENT_ENV] == "kirocrew"


def test_only_the_claude_launch_adds_the_agent_name(tmp_path: Path) -> None:
    added = capture_mod.capture(ACP_BACKEND_KAS, tmp_path)["env_added"]
    assert KIROCREW_RUNTIME_AGENT_ENV not in added


_resolve_spawn = ClaudeLaunch.resolve_spawn


async def _resolve_without_agent(self: ClaudeLaunch, ctx: Any) -> Any:
    plan = await _resolve_spawn(self, ctx)
    ctx.session._agent = ""
    return plan


def test_a_claude_session_with_no_agent_names_none(tmp_path: Path) -> None:
    added = capture_mod.capture(
        ACP_BACKEND_CLAUDE,
        tmp_path,
        extra_patches=[patch.object(ClaudeLaunch, "resolve_spawn", _resolve_without_agent)],
    )["env_added"]
    assert KIROCREW_RUNTIME_AGENT_ENV not in added


def test_a_claude_session_on_a_runtime_process_names_its_agent(harness, tmp_path: Path) -> None:
    async def _run() -> Any:
        state = await harness.prepare_session(
            work_dir=tmp_path,
            agent="faber-coder",
            model="",
            session_key="subagent:0123456789abcdef",
            channel_id="",
            memory_mode="persistent",
        )
        await harness.adopt_session_spec(state, None)
        return state

    state = asyncio.run(_run())
    meta = harness.session_meta(state, [], zero_tools=False, stub_token="tok-1")
    assert meta["claudeCode"]["options"]["env"][KIROCREW_RUNTIME_AGENT_ENV] == "faber-coder"
    asyncio.run(harness.end_session(state))


def test_a_runtime_session_with_no_agent_names_the_default_one(tmp_path: Path) -> None:
    state = ClaudeSharedSession(
        work_dir=tmp_path, model="", agent=None, session_key="", channel_id=""
    )
    assert state.session_identity_env("")[KIROCREW_RUNTIME_AGENT_ENV] == "kirocrew"
