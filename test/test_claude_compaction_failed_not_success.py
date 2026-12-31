"""A Claude in-place compaction that the adapter reports failed is not reported compacted.

``CompactionCoordinator._compact_session`` takes its in-place arm for a backend that
keeps its native session across ``/compact`` (claude-agent-acp). That arm awaits
``provider.compact()`` and treated a normal return as a finished compaction. But
``AcpProvider.compact()`` does not raise when the adapter answers the ``/compact``
with its ``Compacting failed: <reason>`` notice: it keeps the ``failed`` status for
the next ``wait_for_compaction()`` and returns. The arm must read that verdict, or an
automatic or idle compaction the harness refused is announced "compacted",
counted ``success=true``, empties the Context bar and marks the chat for a
startup-context reinjection.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.acp.types import EVENT_COMPACTION_STATUS, AcpEvent
from kiro_crew.agent_sdk.backend_identity import ACP_BACKEND_CLAUDE
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager
from kiro_crew.session_idle_compaction import COMPACT_TRIGGER_IDLE

KEY = "dashboard:chat-1"
TRIGGERS = pytest.mark.parametrize("trigger", ["threshold", COMPACT_TRIGGER_IDLE])
FAILED = [
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started", title=""),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="failed", title="rate limit exceeded"),
]
COMPLETED = [
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started", title=""),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title=""),
]


def _claude_provider(events: list[AcpEvent]) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE)
    provider._client = MagicMock()
    provider._client.backend = ACP_BACKEND_CLAUDE
    provider._client.confirm_member_projection = AsyncMock()
    provider._client.turn_finished_cleanly = lambda: True

    async def _stream(_message):
        for event in events:
            yield event

    provider._client.stream_events = MagicMock(side_effect=_stream)
    return provider


async def _run(cfg, events: list[AcpEvent], trigger: str):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    await mgr.get_or_create(KEY)
    mgr.release(KEY)
    provider = _claude_provider(events)
    provider.context_usage_pct = lambda: 92.0  # a failed compaction leaves the meter alone
    mgr._sessions[KEY].provider = provider
    calls: list[tuple[str, float, bool]] = []

    async def cb(key, pct, *, success, outcome="compacted", method="native"):
        calls.append((key, pct, success))

    mgr.set_compact_callback(cb)
    if trigger == COMPACT_TRIGGER_IDLE:
        # What ``IdleCompaction.compact_if_idle`` records before it calls the seam.
        mgr._compaction.state.compaction_triggers[KEY] = COMPACT_TRIGGER_IDLE
    counted: list[dict] = []
    with patch(
        "kiro_crew.session_compaction.emit_counter",
        side_effect=lambda _name, labels: counted.append(labels),
    ):
        outcome = await mgr._compact_session(KEY, 92.0)
    return mgr, provider, calls, outcome, counted


@TRIGGERS
@pytest.mark.asyncio
async def test_a_failed_claude_compaction_is_reported_failed(cfg, trigger):
    mgr, provider, calls, outcome, counted = await _run(cfg, FAILED, trigger)

    assert outcome == "failed"
    # success=False: the failure notice, and no 0% Context-bar reset.
    assert calls == [(KEY, 92.0, False)]
    assert [labels["success"] for labels in counted] == [False]
    assert KEY in mgr._compaction.state.cooldown_until
    assert mgr._sessions[KEY].needs_context_reinjection is False
    # The arm consumed the verdict, so no later wait reads the same stale failure.
    assert provider._compact_result is None
    assert (await provider.wait_for_compaction())["type"] == "completed"


@pytest.mark.asyncio
async def test_a_refused_claude_compaction_is_reported_failed(cfg):
    """A ``compact()`` refused for an unresolved earlier status sends nothing."""
    with patch("kiro_crew.acp.stale_compaction.provider_refuses_compaction", return_value=True):
        mgr, provider, calls, outcome, counted = await _run(cfg, COMPLETED, "threshold")

    assert outcome == "failed"
    assert calls == [(KEY, 92.0, False)]
    assert [labels["success"] for labels in counted] == [False]
    assert provider._client.stream_events.call_count == 0


@TRIGGERS
@pytest.mark.asyncio
async def test_a_completed_claude_compaction_is_still_reported_compacted(cfg, trigger):
    mgr, _provider, calls, outcome, counted = await _run(cfg, COMPLETED, trigger)

    assert outcome == "ok"
    assert calls == [(KEY, 92.0, True)]
    assert [labels["success"] for labels in counted] == [True]
    assert mgr._sessions[KEY].needs_context_reinjection is True


@TRIGGERS
@pytest.mark.asyncio
async def test_a_claude_compaction_with_no_status_is_settled_as_before(cfg, trigger):
    """No verdict (a mock adapter, a Stop-ended turn) keeps today's answer."""
    _mgr, _provider, calls, outcome, _counted = await _run(cfg, [], trigger)

    assert outcome == "ok"
    assert calls == [(KEY, 92.0, True)]
