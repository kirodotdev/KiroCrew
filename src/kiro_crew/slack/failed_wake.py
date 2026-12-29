"""What goes on from a native Slack thread's job-end turn that failed.

KAS ends a turn it started with the stop reason ``error`` when that turn fails (a rate
limit, a short network cut) and starts nothing again. The turn answered no prompt, so
there is none to send again. :func:`events` sends one instead, in the same session and
under the same permit, so the thread gets one reply: the prompt a dashboard chat and a
sub-agent send (``background_settle.FAILED_WAKE_PROMPT``). The notice that opened the
failed turn is in the session's history, and the ones it did not read go with the prompt
(``agent_sdk.held_job_notices``).

A failure of that prompt is retried on the curve and within the bounds of a dashboard
turn's (``llm_helpers``), and once these are spent it raises: the reader
(``slack.wake_turns``) then says in the thread that the turn could not finish.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices

logger = logging.getLogger(__name__)

#: How often a wait reads whether a Stop was pressed.
_STOP_POLL_SECS = 0.25


async def events(turn: Any, provider: Any, stopped: Callable[[], bool]) -> AsyncIterator[Any]:
    """The events of *turn*, a job-end turn on *provider*, and of the prompt that goes on
    from it when a job's news was lost with it.

    *stopped* says whether a Stop was pressed: nothing is sent after one. A turn read just
    before a typed prompt (``_wake_inline``) is not gone on from: that prompt carries the
    news.
    """
    from kiro_crew.slack.handler import EVENT_COMPLETE

    end = None
    async for event in provider.stream_unsolicited():
        if event.kind == EVENT_COMPLETE:
            end = event
            break
        yield event
    if end is None:
        return
    session_id = bt.provider_session(provider)[0]
    if turn._wake_inline or stopped() or not _lost_news(end, session_id):
        yield end
        return
    # The prompt's turn is as unattended as the one it goes on from.
    bt.STORE.note_wake_prompt(session_id, True)
    try:
        async for event in _go_on(turn, provider, stopped):
            yield event
    finally:
        bt.STORE.note_wake_prompt(session_id, False)


def _lost_news(end: Any, session_id: str) -> bool:
    """Whether the turn that *end* ended failed, or ended well with a notice still owed:
    a turn KAS starts carries none that an earlier failed turn left."""
    from kiro_crew.slack.handler import stop_reason_landed

    if end.stop_reason == held_job_notices.STOP_FAILED:
        return True
    return stop_reason_landed(end.stop_reason or "") and held_job_notices.has_owed(session_id)


async def _go_on(turn: Any, provider: Any, stopped: Callable[[], bool]) -> AsyncIterator[Any]:
    """The events of the prompt that goes on, its transient failures retried."""
    from kiro_crew.llm_helpers import (
        TRANSIENT_RETRIES,
        acp_error_is_throttle,
        acp_error_is_transient,
        connection_recovery_open,
        connection_retry_delay,
        throttle_retry_delay,
    )
    from kiro_crew.llm_helpers_parts.turn_stream import _TURN_ACTED_KINDS, _discard_failed_prompt
    from kiro_crew.providers.base import LLMEvent
    from kiro_crew.slack.handler import EVENT_COMPLETE, STOP_REASON_CANCELLED
    from kiro_crew.subagent_parts.run_limits import _TRANSIENT_CONTINUE_MSG

    prompt = background_settle.FAILED_WAKE_PROMPT
    delay = background_settle.FAILED_WAKE_SETTLE_SECS
    wake_seq = turn._wake_seq
    acted, retries, first_retry = False, 0, 0.0
    while True:
        until = time.monotonic() + delay
        while not stopped() and (left := until - time.monotonic()) > 0:
            await asyncio.sleep(min(left, _STOP_POLL_SECS))
        if stopped() or turn.sessions.get_provider(turn.session_key) is not provider:
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
            return
        turn._wake_seq = 0  # a Stop from here cancels this prompt, not the ended wake
        try:
            async for event in provider.stream(prompt):
                acted = acted or event.kind in _TURN_ACTED_KINDS
                yield event
            return
        except Exception as exc:
            turn._wake_seq = wake_seq
            if not acp_error_is_transient(exc) or prompt == _TRANSIENT_CONTINUE_MSG:
                raise
            if retries >= TRANSIENT_RETRIES and not connection_recovery_open(exc, first_retry):
                raise
            retries += 1
            first_retry = first_retry or time.monotonic()
            if acted:
                # A tool may have run: go on, once, instead of starting over.
                prompt = _TRANSIENT_CONTINUE_MSG
            else:
                await _discard_failed_prompt(provider, "Slack job-end turn")
            throttled = acp_error_is_throttle(exc)
            delay = throttle_retry_delay(retries) if throttled else connection_retry_delay(retries)
            logger.warning(
                "Slack job-end turn in %s: transient error (retry %d), trying again in %.1fs: %s",
                turn.session_key,
                retries,
                delay,
                exc,
            )


__all__ = ["events"]
