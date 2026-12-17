"""A Claude ``/compact`` sent through ``AcpProvider.compact()`` is answered with no
extra read of the adapter's stdout once its turn has ended.

claude-agent-acp finishes a manual ``/compact`` inside the ``session/prompt`` turn
(``ACP_BACKENDS_INLINE_COMPACTION``): the native ``compaction_update`` lifecycle and
the post-compaction ``usage_update`` both arrive before the prompt's answer
(``test/fixtures/acp_frames/claude/compaction-summary.jsonl``). The turn's own
``completed`` is cached by ``compact()``, and ``wait_for_compaction()`` then
grace-drains the client for kiro-cli's post-compaction ``_kiro.dev/metadata``, a
frame the Claude adapter never sends. On the pin that drain reads stdout for the
whole ``_POST_COMPACTION_METADATA_GRACE_SECS`` (5 s) before the channel can say
"Context compacted".

The test counts the reads the wait makes after the turn, and the budget each asks for.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import STOP_REASON_END_TURN, JsonRpcMessage
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_INLINE_COMPACTION,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SESSION = "claude-session-compact"


def _update(update: dict[str, Any]) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": SESSION, "update": update},
        }
    )


def _provider(backend: str) -> AcpProvider:
    provider = AcpProvider(acp_backend=backend)
    client = provider._client
    client._session_id = SESSION
    provider._ready_confirmed_session = AsyncMock()  # type: ignore[method-assign]
    provider.essential_delivery = MagicMock()
    return provider


def _script_compact_turn(provider: AcpProvider) -> None:
    """``stream_events`` runs the real dispatch loop over a Claude /compact turn."""
    client = provider._client
    compaction = {"sessionUpdate": "compaction_update", "compactionId": "c1"}
    frames = [
        ("update", _update({**compaction, "status": "in_progress"})),
        ("update", _update({**compaction, "status": "completed"})),
        ("update", _update({"sessionUpdate": "usage_update", "used": 4148, "size": 1000000})),
        ("complete", JsonRpcMessage(id=1, result={"stopReason": STOP_REASON_END_TURN})),
    ]

    async def _fake_loop(req_id, timeout):
        for frame in frames:
            yield frame

    client._prompt_loop = _fake_loop  # type: ignore[assignment]

    def _stream_events(message, *args, **kwargs):
        return client._dispatch_events(req_id=1, timeout=FALLBACK_TIMEOUT_SECS)

    client.stream_events = _stream_events  # type: ignore[assignment]


def _count_reads(client) -> list[float]:
    """Replace stdout reads with a counter; each read reports a quiet pipe at once."""
    budgets: list[float] = []

    async def _read_message(timeout: float = 0.0, **_kw):
        budgets.append(float(timeout))
        # A quiet pipe ends the drain on the first read, so the test spends no wall
        # time; production blocks here for the whole requested budget.
        raise TimeoutError("quiet pipe")

    client._read_message = _read_message
    return budgets


def _shared_handle(backend: str) -> tuple[AcpSessionHandle, Any, AsyncMock]:
    """A shared-runtime session handle whose own metadata drain is counted."""
    runtime = MagicMock()
    runtime.acp_backend = backend
    handle = AcpSessionHandle(SESSION, asyncio.Queue(), runtime)
    drain = AsyncMock(return_value=False)
    handle._drain_post_compaction_metadata = drain  # type: ignore[method-assign]
    return handle, runtime, drain


@pytest.mark.asyncio
async def test_claude_compact_wait_reads_no_stdout_after_its_turn() -> None:
    provider = _provider(ACP_BACKEND_CLAUDE)
    _script_compact_turn(provider)

    await provider.compact()
    # The turn reported its own compaction, and the meter reads the usage it sent.
    assert provider._compact_result == {"type": "completed", "summary": ""}
    assert provider._client.last_prompt_stats.context_used_tokens == 4148

    budgets = _count_reads(provider._client)
    result = await provider.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS)

    assert result["type"] == "completed"
    # Nothing is owed after an inline compaction's turn: no read, no grace budget.
    assert budgets == [], f"post-turn stdout reads (seconds each asked for): {budgets}"
    # The meter still holds the adapter's post-compaction reading.
    assert provider._client.last_prompt_stats.context_used_tokens == 4148


@pytest.mark.asyncio
async def test_kiro_cached_compaction_still_drains_for_its_metadata() -> None:
    """The sibling the fix must keep: kiro-cli sends the real post-compaction
    percentage about a second after its completed status."""
    provider = _provider(ACP_BACKEND_KIRO)
    provider._compact_result = {"type": "completed", "summary": "s"}
    budgets = _count_reads(provider._client)

    result = await provider.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS)

    assert result == {"type": "completed", "summary": "s"}
    assert len(budgets) == 1


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_INLINE_COMPACTION))
@pytest.mark.asyncio
async def test_no_inline_harness_reads_stdout_after_a_cached_completed(backend: str) -> None:
    """Every member of ``ACP_BACKENDS_INLINE_COMPACTION`` ends its compaction inside
    the turn, so a cached ``completed`` is answered without a post-turn read."""
    provider = _provider(backend)
    provider._compact_result = {"type": "completed", "summary": ""}
    budgets = _count_reads(provider._client)

    result = await provider.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS)

    assert result["type"] == "completed"
    assert budgets == [], f"{backend}: post-turn stdout reads {budgets}"


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO], ids=["claude", "kiro"])
@pytest.mark.asyncio
async def test_a_cached_failed_is_returned_unchanged(backend: str) -> None:
    provider = _provider(backend)
    failed = {"type": "failed", "summary": "context too large to summarize"}
    provider._compact_result = dict(failed)
    budgets = _count_reads(provider._client)

    result = await provider.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS)

    assert result == failed
    assert budgets == []


@pytest.mark.asyncio
async def test_a_shared_codex_session_is_not_drained_after_a_cached_completed() -> None:
    """On the shared runtime the provider's client is an ``AcpSessionProvider``,
    whose drain passes through to the session handle's queue drain."""
    handle, runtime, drain = _shared_handle(ACP_BACKEND_CODEX)
    provider = _provider(ACP_BACKEND_CODEX)
    provider._client = AcpSessionProvider(handle, runtime)  # type: ignore[assignment]
    provider._compact_result = {"type": "completed", "summary": ""}

    result = await provider.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS)

    assert result == {"type": "completed", "summary": ""}
    assert drain.await_count == 0


@pytest.mark.parametrize(
    "backend, drains",
    [(ACP_BACKEND_CLAUDE, 0), (ACP_BACKEND_CODEX, 0), (ACP_BACKEND_KIRO, 1)],
    ids=["claude", "codex", "kiro"],
)
@pytest.mark.asyncio
async def test_the_shared_handle_drains_only_where_metadata_follows(
    backend: str, drains: int
) -> None:
    """A bare shared-runtime session provider waits on the handle itself, whose
    cached mid-turn ``completed`` follows the same rule as the provider's."""
    handle, _runtime, drain = _shared_handle(backend)
    handle._compact_result = {"type": "completed", "summary": ""}

    result = await handle.wait_for_compaction(timeout=FALLBACK_TIMEOUT_SECS)

    assert result == {"type": "completed", "summary": ""}
    assert drain.await_count == drains
