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

Each send passes the wake's own admission again, and its Stop check runs under the
transport's write lock. A turn KAS started meanwhile for another job goes first, as in a
dashboard chat: the runner reads it next, and its end decides whether a prompt goes on.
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


class NotSent(Exception):
    """Nothing goes on from the failed turn: a Stop, a thread or channel that takes no
    wake reply now, or another job's turn that waits to be read."""


async def events(turn: Any, provider: Any, stopped: Callable[[], bool]) -> AsyncIterator[Any]:
    """The events of *turn*, a job-end turn on *provider*, and of the prompt that goes on
    from it when a job's news was lost with it.

    *stopped* says whether a Stop was pressed: nothing is sent after one. A turn read just
    before a typed prompt (``_wake_inline``) is not gone on from: that prompt carries the
    news. The turn counts on the wake caps at its first event, its end included, and the
    one end yielded carries the usage of both. Raises :class:`NotSent`.
    """
    from kiro_crew.llm_helpers_parts.turn_usage import _sum_usage
    from kiro_crew.slack import wake_turns
    from kiro_crew.slack.handler import EVENT_COMPLETE, stop_reason_landed

    end = None
    counted = False
    async for event in provider.stream_unsolicited():
        if not counted and not stopped():
            # Admitted: only now does the wake count, with no second check (the next
            # wake is the one a cap filled since then refuses).
            wake_turns._count_wake(turn.session_key)
        counted = True
        if event.kind == EVENT_COMPLETE:
            end = event
            break
        yield event
    if end is None:
        return
    session_id = bt.provider_session(provider)[0]
    landed = stop_reason_landed(end.stop_reason or "")
    if (
        turn._wake_inline
        or stopped()
        or not held_job_notices.news_lost(session_id, end.stop_reason, landed=landed)
    ):
        yield end
        return
    # The prompt's turn is as unattended as the one it goes on from.
    bt.STORE.note_wake_prompt(session_id, True)
    try:
        async for event in _go_on(turn, provider, stopped):
            if event.kind == EVENT_COMPLETE:
                if end.usage and event.usage:
                    event.usage = _sum_usage(end.usage, event.usage)
                else:
                    event.usage = event.usage or end.usage
            yield event
    finally:
        bt.STORE.note_wake_prompt(session_id, False)


async def _go_on(turn: Any, provider: Any, stopped: Callable[[], bool]) -> AsyncIterator[Any]:
    """The events of the prompt that goes on, its transient failures retried."""
    from kiro_crew.agent_sdk import request_limit as request_limit_gate
    from kiro_crew.dashboard.chat_runner import _shared_dependency_delay
    from kiro_crew.llm_helpers import (
        TRANSIENT_RETRIES,
        acp_error_is_throttle,
        acp_error_is_transient,
        connection_recovery_open,
        connection_retry_delay,
        throttle_retry_delay,
    )
    from kiro_crew.llm_helpers_parts.turn_stream import _TURN_ACTED_KINDS, _discard_failed_prompt
    from kiro_crew.llm_helpers_parts.turn_usage import (
        TurnUsage,
        _attempt_usage,
        _billing_stats,
        _sum_usage,
    )
    from kiro_crew.slack import wake_turns
    from kiro_crew.slack.handler import EVENT_COMPLETE, STOP_REASON_CANCELLED, LLMEvent
    from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

    prompt = background_settle.FAILED_WAKE_PROMPT
    delay = background_settle.FAILED_WAKE_SETTLE_SECS
    wake_seq = turn._wake_seq
    acted, retries, first_retry = False, 0, 0.0
    spent = TurnUsage()  # what the failed prompts were billed: each send starts new stats

    def gate() -> None:
        """Memory only: the transport calls it right before it writes the prompt."""
        if (
            stopped()
            or turn.sessions.get_provider(turn.session_key) is not provider
            or not wake_turns.thread_open(turn)
        ):
            raise NotSent

    while True:
        until = time.monotonic() + delay
        while not stopped() and (left := until - time.monotonic()) > 0:
            await asyncio.sleep(min(left, _STOP_POLL_SECS))
        if await wake_turns.hold_now(turn.channel):
            raise NotSent
        gate()
        # No await from here to the send, whose drain would take that turn over.
        if wake_turns._pending(turn, provider):
            if not turn.answer.accumulated:
                raise NotSent
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED, usage=spent)
            return
        turn._wake_seq = 0  # a Stop from here cancels this prompt, not the ended wake
        answered, stats = False, _billing_stats(provider)
        try:
            async for event in provider.stream(prompt, prompt_gate=gate):
                answered = answered or event.kind in _TURN_ACTED_KINDS
                if event.kind == EVENT_COMPLETE and event.usage:
                    event.usage = _sum_usage(spent, event.usage)
                yield event
            return
        except Exception as exc:
            turn._wake_seq = wake_seq
            acted = acted or answered
            spent = _sum_usage(spent, _attempt_usage(provider, since=stats))
            if not acp_error_is_transient(exc):
                raise
            # One continue, except for Kiro's per-user limit while the request limit gate
            # paces it: TRANSIENT_RETRIES below bounds those.
            if prompt == _TRANSIENT_CONTINUE_MSG and not request_limit_gate.paces(exc):
                raise
            if retries >= TRANSIENT_RETRIES and not connection_recovery_open(exc, first_retry):
                raise
            retries += 1
            first_retry = first_retry or time.monotonic()
            held = not answered and not await _discard_failed_prompt(provider, "Slack job-end turn")
            if acted:
                # A tool may have run: go on instead of starting over.
                prompt = _TRANSIENT_CONTINUE_MSG
            elif held:
                raise  # the session may still hold it: sent again, it would run twice
            throttled = acp_error_is_throttle(exc)
            delay = throttle_retry_delay(retries) if throttled else connection_retry_delay(retries)
            if request_limit_gate.paces(exc):
                delay = request_limit_gate.retry_delay(delay)
            # No sooner than the provider asked for, here or in another session.
            delay = _shared_dependency_delay(exc, delay, slot_key=turn.session_key)
            logger.warning(
                "Slack job-end turn in %s: transient error (retry %d), trying again in %.1fs: %s",
                turn.session_key,
                retries,
                delay,
                exc,
            )


__all__ = ["NotSent", "events"]
