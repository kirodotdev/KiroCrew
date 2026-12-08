"""A compaction that ends in the still-critical reset is announced as a reset.

``_reset_still_critical`` resets the session with ``clear_conversation=True``: the
native resume sid is cleared and the successor's replay is suppressed, so the next
turn starts with none of the conversation. The compact callback that follows says
``reset``, and both surfaces say the session was reset and starts without the
conversation, never "Auto-compacted" or "continues where it left off". Everything
keyed on ``success`` (the context bar, the counter, the reinjection mark, the
crew-log record) is unchanged.

Counting tests: they count callbacks and the outcome each one carries; no clocks.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_state_ws_helpers import state_fixture  # noqa: F401 -- requested by name

from kiro_crew import session_compaction
from kiro_crew.agent_sdk.backend_identity import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard.chat_compaction_notice import (
    CHANNEL_COMPACT_NOTICE,
    CHANNEL_COMPACT_RESET_NOTICE,
    notice_text,
)
from kiro_crew.dashboard.state_parts.session_events import (
    _AUTO_COMPACT_NOTICE,
    _AUTO_COMPACT_RESET_NOTICE,
)
from kiro_crew.metrics.events import CONTEXT_COMPACTIONS
from kiro_crew.session import SessionManager
from kiro_crew.session_compaction import COMPACT_OUTCOME_COMPACTED, COMPACT_OUTCOME_RESET

KEY = "dashboard:chat-1"
ARMS = pytest.mark.parametrize("claude", [False, True], ids=("in-place-arm", "claude-arm"))


def _factory(*, claude: bool, after: float):
    """A provider at 100% whose compaction completes and then reads a confirmed *after*."""

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        m.has_active_turn = lambda: False
        state = {"compacted": False}
        m.context_usage_pct = lambda: after if state["compacted"] else 100.0
        m.context_usage_unknown = lambda: False

        async def _stream(_cmd):
            for ev in []:
                yield ev  # pragma: no cover - the status arrives through the wait

        m.stream_command = MagicMock(side_effect=_stream)

        async def _wait(timeout=None):
            state["compacted"] = True
            return {"type": "completed"}

        m.wait_for_compaction = AsyncMock(side_effect=_wait)

        async def _compact():
            state["compacted"] = True

        m.compact = AsyncMock(side_effect=_compact)
        if claude:
            m.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
        return m

    return factory


async def _compact(monkeypatch, *, claude: bool, after: float, decline: bool = False):
    """Run one threshold compaction; return what it reported and what it recorded."""
    mgr = SessionManager(KiroCrewConfig(), provider_factory=_factory(claude=claude, after=after))
    calls: list[tuple[bool, str]] = []
    counted: list[dict] = []
    applied: list[float] = []
    marked: list[str] = []

    async def on_compacted(
        key, pct, *, success, outcome=COMPACT_OUTCOME_COMPACTED, method="native"
    ):
        calls.append((success, outcome))

    def _count(name, labels, *args, **kwargs):
        if name == CONTEXT_COMPACTIONS:
            counted.append(dict(labels))

    monkeypatch.setattr(session_compaction, "emit_counter", _count)
    monkeypatch.setattr(
        crew_log_emit, "on_compaction_applied", lambda _sid, **kw: applied.append(kw["pct_after"])
    )
    monkeypatch.setattr(mgr, "mark_needs_reinjection", marked.append)
    if decline:
        # A turn took the permit first: ``skip_if_busy`` declines the reset.
        monkeypatch.setattr(mgr, "reset", AsyncMock(return_value=False))
    mgr.set_compact_callback(on_compacted)
    provider, _, _ = await mgr.get_or_create(KEY)
    mgr.release(KEY)
    try:
        verdict = await mgr.compact_if_needed(KEY)
        record = {
            "verdict": verdict,
            "calls": calls,
            "counted": counted,
            "applied": applied,
            "marked": marked,
            "kept": mgr.has_session(KEY),
            "suppressed": mgr.consume_replay_suppression(KEY),
            "shutdowns": provider.shutdown.await_count,
        }
    finally:
        pending = [t for t in mgr._background_tasks if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await mgr.close_all()
    return record


@pytest.mark.asyncio
@ARMS
async def test_a_still_critical_reset_reports_the_reset_outcome(monkeypatch, claude):
    got = await _compact(monkeypatch, claude=claude, after=96.0)

    # The reset really happened: the session is gone and its successor's replay is
    # suppressed, so the next turn starts with no conversation.
    assert (got["verdict"], got["kept"], got["suppressed"], got["shutdowns"]) == (
        "reset",
        False,
        True,
        1,
    )
    assert got["calls"] == [(True, COMPACT_OUTCOME_RESET)]
    # Everything keyed on success is as before.
    assert [c["success"] for c in got["counted"]] == [True]
    assert got["applied"] == [96.0]
    assert got["marked"] == [KEY]


@pytest.mark.asyncio
@ARMS
async def test_a_declined_reset_still_reports_compacted(monkeypatch, claude):
    got = await _compact(monkeypatch, claude=claude, after=96.0, decline=True)

    assert (got["verdict"], got["kept"]) == ("ok", True)
    assert got["calls"] == [(True, COMPACT_OUTCOME_COMPACTED)]


@pytest.mark.asyncio
@ARMS
async def test_an_effective_compaction_still_reports_compacted(monkeypatch, claude):
    got = await _compact(monkeypatch, claude=claude, after=40.0)

    assert (got["verdict"], got["kept"], got["suppressed"]) == ("ok", True, False)
    assert got["calls"] == [(True, COMPACT_OUTCOME_COMPACTED)]


@pytest.mark.parametrize("namespace", ["telegram", "slack", "discord"])
def test_a_channel_is_told_the_session_was_reset(namespace):
    text = notice_text(namespace, 100.0, success=True, outcome=COMPACT_OUTCOME_RESET)

    assert text == CHANNEL_COMPACT_RESET_NOTICE.format(pct=100.0)
    assert "continues where it left off" not in text
    assert "summary" not in text
    # The reset drops the queue on purpose, so nothing promises it is kept, and a
    # channel sender whose message queued during the compaction is asked to resend.
    assert "kept" not in text
    assert "send it again" in text
    assert notice_text(namespace, 100.0, success=True) == CHANNEL_COMPACT_NOTICE.format(pct=100.0)


@pytest.mark.asyncio
async def test_the_dashboard_row_says_reset_and_the_bar_still_resets(state):
    slot = state.get_or_create_slot("chat-1")
    state.broadcast_context_usage = MagicMock()
    state.wire_session_compact_callback()
    cb = state.sessions.set_compact_callback.call_args[0][0]

    await cb(KEY, 100.0, success=True, outcome=COMPACT_OUTCOME_RESET)
    await cb(KEY, 92.0, success=True)

    reset_row, compacted_row = (m["content"] for m in slot.messages[-2:])
    assert reset_row == _AUTO_COMPACT_RESET_NOTICE.format(pct=100.0)
    assert "Auto-compacted" not in reset_row
    assert "kept" not in reset_row
    assert compacted_row == _AUTO_COMPACT_NOTICE.format(pct=92.0)
    assert [c.args[1].get("reset") for c in state.broadcast_context_usage.call_args_list] == [
        True,
        True,
    ]
