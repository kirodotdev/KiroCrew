"""Shared fakes for the dashboard chat test files (``test_dashboard_chat*.py``).

``_provider_mock`` stays importable from ``test_dashboard_chat`` as well, which
``test_chat_close_interrupts_turn.py`` imports it from.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from chat_test_helpers import _make_state


def _provider_mock() -> AsyncMock:
    """A stand-in for the ACP session provider a chat turn drives.

    The turn surface is async, but the telemetry accessors (``context_usage_pct`` ...,
    ``pop_pending_oauth_requests``) are sync; as ``AsyncMock`` children they would leak
    unawaited coroutines reported against a later test. Tests override what they assert.
    """
    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.mcp_session_report = MagicMock(return_value=None)
    client.available_models = MagicMock(return_value=[])
    client.client.pop_pending_oauth_requests = MagicMock(return_value=[])
    return client


# The ``_run_chat`` harness for tests that drive a whole turn through the chat runner.


def run_chat_state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.push_refresh = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    return state


def wire_run_chat_sessions(state, client):
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.get_pid = MagicMock(return_value=None)
    state.sessions.check_context_usage = MagicMock()
    state.sessions.record_success = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.sessions.release = MagicMock()
    # reset is an AsyncMock so we can assert it is NEVER awaited — a
    # transient 5xx must NOT reset the (still-alive) session.
    state.sessions.reset = AsyncMock()
    # discard_conversation is the poisoned-conversation escalation (clears
    # the resume sid, keeps the session-map entry with its channel
    # linkage); mocked so tests can assert exactly when it fires.
    state.sessions.discard_conversation = AsyncMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))


def run_chat_client(stream):
    client = _provider_mock()
    client.context_usage_pct = MagicMock(return_value=0.0)
    # These are sync accessors on the real provider client; _run_chat
    # calls them without awaiting, so a bare AsyncMock attribute here
    # would leave an unawaited coroutine per turn.
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.mcp_session_report = MagicMock(return_value=None)
    client.pop_pending_oauth_requests = MagicMock(return_value=[])
    client.available_models = MagicMock(return_value=[])
    # _drain_session_init_oauth_requests reaches pop_pending_oauth_requests
    # via client.client (the nested ACP client), not the front client
    # itself; leaving client.client as a bare AsyncMock attribute would
    # make that nested lookup resolve to another never-awaited coroutine.
    client.client = None
    client.stream = stream
    client.stream_command = stream
    # The poisoned-conversation canary reads the session's served model
    # via the provider's PUBLIC served_model accessor — mock that public
    # seam, not the provider internals it happens to be backed by.
    client.served_model = "claude-test-model"
    return client


async def drain_background(state, limit=30):
    """Drive the finally-block re-queue cascade (each retry spawns a
    background _run_chat task) to completion. Bounded by the retry budget.
    A chat's automatic resume timer (``dashboard/transient_resume.py``) is not
    part of the cascade: it would hold the drain for its whole backoff."""
    for _ in range(limit):
        recovery = getattr(state, "_worker_recovery", None)
        if recovery is not None and recovery.task is not None:
            recovery.task.cancel()
        pending = [t for t in list(state._background_tasks) if not t.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)
