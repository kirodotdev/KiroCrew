"""A shared-runtime Claude chat carries the project's CLAUDE.md exactly once.

Claude Code loads it through the ``project`` setting source; Crew carries it only when
the session's envelope left that source out. The provider reads which, from the
shared session's own harness state, as the per-chat client reads its own.
"""

from __future__ import annotations

import asyncio

import pytest
import test_claude_shared_runtime as shared

from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.context_assembly.inclusion import steering_resources_part
from kiro_crew.providers.acp import AcpProvider

harness = shared.harness


def _provider(session, runtime) -> AcpProvider:
    provider = AcpProvider.__new__(AcpProvider)
    provider._client = AcpSessionProvider(session, runtime)
    return provider


@pytest.mark.parametrize("held", [False, True], ids=["project-loads", "project-held"])
def test_a_shared_claude_chat_carries_claude_md_once(harness, tmp_path, held):
    (tmp_path / "CLAUDE.md").write_text("Use tabs.", encoding="utf-8")
    plane = shared._Plane({"sessionId": "s-1", "modes": {"currentModeId": "default"}})
    runtime = shared._claude_runtime(plane)
    session = asyncio.run(runtime.create_session(cwd=str(tmp_path), agent="kirocrew"))
    # What the session's own envelope recorded (``_claude_session_meta``).
    runtime._session_harness_states["s-1"]._claude_project_memory_loaded = not held
    try:
        loads = _provider(session, runtime).loads_project_memory
        carried = steering_resources_part(
            agent=None,
            provider_type="claude_code",
            essentials="[member]",
            context_groups=None,
            project=str(tmp_path),
            loads_project_memory=loads,
        )
    finally:
        asyncio.run(runtime.terminate_session("s-1"))

    assert loads is (not held)
    # Claude Code reads it once when the source loads; else Crew carries it once.
    assert carried.count("Use tabs.") == (1 if held else 0)
