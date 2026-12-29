"""A manual ``/compact`` on an inline-compacting backend whose turn did not end
cleanly must not be answered "Conversation compacted."

On a member of ``ACP_BACKENDS_INLINE_COMPACTION`` (codex, opencode, goose, pi,
copilot, mimocode, claude's fallback arm) the turn's own ``end_turn`` is the only
evidence a compaction ran (``AcpClient.turn_finished_cleanly``,
``AcpProvider._inline_turn_finished_cleanly``). A /compact the person stopped, one
the harness ended with a refusal or a token limit, one that reported no reason,
and one closed by a synthesized completion compacted nothing.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from dashboard_chat_helpers import _provider_mock

from kiro_crew.acp.types import ACP_BACKEND_OPENCODE
from kiro_crew.acp.types_stop import (
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    STOP_REASON_MAX_TOKENS,
    STOP_REASON_REFUSAL,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_INLINE_COMPACTION
from kiro_crew.agent_sdk.capabilities import capabilities_for


def _client(stop_reason: str, backend: str, synthetic: bool):
    from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

    client = _provider_mock()
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.wait_for_compaction = AsyncMock(return_value={"type": "timeout"})

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason, synthetic_completion=synthetic)

    client.stream = _stream
    client.stream_command = _stream
    client.capabilities = capabilities_for(backend)
    return client


def _state(tmp_path, monkeypatch):
    tmp_path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    return state


async def _run_compact(
    tmp_path,
    monkeypatch,
    stop_reason: str,
    backend: str = ACP_BACKEND_OPENCODE,
    synthetic: bool = False,
):
    from kiro_crew.dashboard.chat import _run_chat

    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    client = _client(stop_reason, backend, synthetic)
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.broadcast_context_usage = MagicMock()
    await _run_chat(state, slot, "/compact")
    notices = [
        m["content"]
        for m in slot.messages
        if m.get("role") == "assistant" and (m.get("meta") or {}).get("kind") == "compaction"
    ]
    return state, notices


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_INLINE_COMPACTION))
@pytest.mark.parametrize(
    ("stop_reason", "synthetic"),
    [
        (STOP_REASON_CANCELLED, False),
        (STOP_REASON_REFUSAL, False),
        (STOP_REASON_MAX_TOKENS, False),
        ("", False),
        (STOP_REASON_END_TURN, True),
    ],
)
async def test_unclean_inline_compact_is_not_reported_compacted(
    tmp_path, monkeypatch, stop_reason, synthetic, backend
):
    clean, _ = await _run_compact(tmp_path / "clean", monkeypatch, STOP_REASON_END_TURN, backend)
    state, notices = await _run_compact(
        tmp_path / "unclean", monkeypatch, stop_reason, backend, synthetic
    )
    # A stopped turn is answered by the Stop card; any other unclean end says
    # the compaction failed. Neither re-arms skills context or re-sends the meter.
    expected = [] if stop_reason == STOP_REASON_CANCELLED else ["Error: Compaction failed."]
    assert notices == expected
    assert state.sessions.mark_needs_reinjection.call_count == 0
    # The clean run's one extra meter frame is the "compacted" re-send.
    assert state.broadcast_context_usage.call_count == clean.broadcast_context_usage.call_count - 1


@pytest.mark.asyncio
async def test_clean_inline_compact_still_reported_compacted(tmp_path, monkeypatch):
    state, notices = await _run_compact(tmp_path, monkeypatch, STOP_REASON_END_TURN)
    assert notices == ["Conversation compacted."]
    assert state.sessions.mark_needs_reinjection.call_count == 1
