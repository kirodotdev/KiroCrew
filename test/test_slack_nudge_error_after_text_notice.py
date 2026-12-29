"""A Slack auto-nudge wake whose turn ends on an ``error:`` after text says so.

The plain wake (a loop with a message, no structured monitor) runs its turn through
``stream_and_collect`` rather than the channel ``TurnDriver``, and posts what it
returns into the thread. ``stream_and_collect`` hands back the text of a turn the
engine ended on an ``error:`` terminal as it does for a finished one, so without a
notice the partial text reads as the whole reply. Each case drives the real
``_fire_slack_nudge`` and the real ``stream_and_collect`` with a scripted provider
and reads what the thread is posted and what is saved for dashboard replay.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_coverage_helpers import _loop, _slack_nudge_orchestrator

from kiro_crew.acp.types_stop import (
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_TOOL_STALL,
)
from kiro_crew.messaging.commands import EMPTY_TURN_NOTICE_ERROR_AFTER_WORK
from kiro_crew.messaging.driver import _ERROR_STOP_GENERIC_LABEL, _ERROR_STOP_LABELS
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.slack import gateway as gw

_PARTIAL = "I checked the first two pull requests. The first one has a failing"


class _Scripted:
    """A provider whose one turn streams *chunks* and completes on *stop_reason*."""

    def __init__(self, chunks: list[str], stop_reason: str) -> None:
        self._chunks = chunks
        self._stop_reason = stop_reason

    async def stream(self, message: object, **_kw: object) -> AsyncIterator[LLMEvent]:
        for chunk in self._chunks:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=chunk)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=self._stop_reason)


async def _posted_and_saved(monkeypatch, chunks: list[str], stop_reason: str) -> tuple[str, str]:
    orch = _slack_nudge_orchestrator()
    orch.conv_log = MagicMock()
    saved = AsyncMock()
    monkeypatch.setattr(gw, "save_conversation_turn_off_loop", saved)
    orch.sessions.get_or_create.return_value = (_Scripted(chunks, stop_reason), False, True)
    assert await orch._fire_slack_nudge(_loop()) is True
    posted = "".join(c.args[1] for c in orch.slack.post_message.await_args_list)
    saved.assert_awaited_once()
    return posted, saved.await_args.args[3]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_reason",
    [
        pytest.param(STOP_REASON_TOOL_STALL, id="tool_stall"),
        pytest.param(STOP_REASON_CANCEL_UNACKED, id="cancel_unacked"),
        pytest.param("error: process exited", id="process_exited"),
        pytest.param("error: backend exploded", id="unknown_error"),
    ],
)
async def test_error_after_text_posts_and_saves_the_text_with_the_notice(monkeypatch, stop_reason):
    posted, saved = await _posted_and_saved(monkeypatch, [_PARTIAL], stop_reason)

    label = _ERROR_STOP_LABELS.get(stop_reason, _ERROR_STOP_GENERIC_LABEL)
    notice = EMPTY_TURN_NOTICE_ERROR_AFTER_WORK.format(reason=label)
    assert saved == _PARTIAL + "\n\n" + notice
    assert _PARTIAL in posted
    assert posted.index(_PARTIAL) < posted.index(notice)


@pytest.mark.asyncio
async def test_a_finished_turn_posts_and_saves_its_reply_alone(monkeypatch):
    reply = "All three pull requests are green."
    posted, saved = await _posted_and_saved(monkeypatch, [reply], "end_turn")

    assert posted.strip() == reply
    assert saved == reply


@pytest.mark.asyncio
async def test_a_failed_compaction_after_text_adds_no_error_notice(monkeypatch):
    posted, saved = await _posted_and_saved(monkeypatch, [_PARTIAL], STOP_REASON_COMPACTION_FAILED)

    assert saved == _PARTIAL
    assert posted.strip() == _PARTIAL


@pytest.mark.asyncio
async def test_an_error_with_no_text_posts_nothing(monkeypatch):
    posted, saved = await _posted_and_saved(monkeypatch, [], STOP_REASON_TOOL_STALL)

    assert posted == ""
    assert saved == ""
