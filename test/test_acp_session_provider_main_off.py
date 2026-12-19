"""Main's own tests for ``test_acp_session_provider.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    METHOD_SESSION_UPDATE,
    AcpPromptStats,
    JsonRpcMessage,
)
from kiro_crew.providers.acp import AcpProvider


def _make_handle(
    session_id: str = "test-session-1",
    is_turn_active: bool = False,
    context_pct: float = 42.0,
    context_used: int = 5000,
    context_window: int = 200000,
) -> MagicMock:
    """Create a mock AcpSessionHandle with configurable defaults."""
    handle = MagicMock()
    handle.session_id = session_id
    handle.memory_mode = "persistent"
    handle.is_turn_active = is_turn_active
    handle.last_prompt_stats = AcpPromptStats(
        context_pct=context_pct,
        context_used_tokens=context_used,
        context_window_tokens=context_window,
    )
    handle.destroy = AsyncMock()
    handle.approve_tool = AsyncMock()
    handle.reject_tool = AsyncMock()
    handle.cancel = AsyncMock()
    handle.wait_turn_done = AsyncMock(return_value=True)
    handle.cancel_went_unacked = False
    return handle


def _make_runtime(alive: bool = True, acp_backend: str = "") -> MagicMock:
    """Create a mock AcpRuntime.

    ``acp_backend`` mirrors the real constructor's default (kiro), because the
    provider's ``backend`` delegates to it rather than returning a constant.
    """
    runtime = MagicMock()
    runtime.is_alive.return_value = alive
    runtime._process = MagicMock(returncode=None if alive else 1)
    runtime._last_activity = 0.0
    runtime.acp_backend = acp_backend
    return runtime


_PROMPT_REQ_ID = 7


def _chunk_frame() -> JsonRpcMessage:
    """One streamed text chunk of the in-flight turn, as the runtime routes it."""
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE,
        params={
            "sessionId": "sA",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "still working "},
            },
        },
    )


def _stopper(via: str, session_provider: AcpSessionProvider) -> AcpSessionProvider | AcpProvider:
    """The provider a Stop calls ``cancel`` on.

    ``session_provider`` is a shared-runtime session reached directly (a
    sub-agent run); ``acp_provider`` is the chat's ``AcpProvider``, whose client
    is that session provider once startup has finished.
    """
    if via == "session_provider":
        return session_provider
    with patch("kiro_crew.providers.acp.AcpClient"):
        wrapper = AcpProvider()
    wrapper._client = session_provider  # type: ignore[assignment]
    return wrapper


_STOP_ENTRY_POINTS = pytest.mark.parametrize("via", ["session_provider", "acp_provider"])


class TestAcpSessionProviderClientCompat:
    """Tests for the AcpClient-compatible API surface."""

    def test_cwd_reports_the_sessions_bound_dir_not_the_shared_runtimes(self):
        """A shared runtime carries sessions opened against different projects.

        The task runtime is started once in workspace A; a task session then opens against
        B. Answering with the runtime's directory reports a workspace this session never
        bound, so reuse validation reads it as moved and evicts a live session -- losing
        its conversation for failing to be somewhere it never was.
        """
        handle = _make_handle()
        handle._bound_cwd = "/workspaces/b"
        runtime = _make_runtime()
        runtime._work_dir = Path("/workspaces/a")
        provider = AcpSessionProvider(handle, runtime)
        assert provider.cwd == "/workspaces/b", (
            "the session bound to B must report B; reporting the runtime's A evicts it "
            f"on every project-scoped claim; got {provider.cwd!r}"
        )


#: Where ``AcpSessionHandle.cleanup_transcript_files`` looks up the sessions dir.
_SESSIONS_DIR_SEAM = "kiro_crew.acp.session_handle_lifecycle.kiro_sessions_dir"
