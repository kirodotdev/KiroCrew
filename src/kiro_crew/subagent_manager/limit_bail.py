"""How a sub-agent run ends the prompt it stops at its turn or child-escalation limit.

``run_turn._run_inner_impl`` answers the request that crossed the limit, records the
failure, and calls :func:`end_limited_prompt`, then writes the tombstone. The backend
bills a prompt in its terminal, so the prompt is cancelled and the run's own stream is
read on to its end, and the terminal's usage is recorded as a completed or stopped
prompt's is. The cancel grace of the provider's transport bounds the wait for the
backend: the session handle ends an unanswered cancel with a ``cancel_unacked``
terminal of its own, and the per-session client raises. Neither is the backend's
terminal, so neither writes a usage row (the "sub-agent stopped at a limit records its
prompt's credits" entry in ``docs/decisions/``).

:func:`keep_streamed_partial` keeps the text a run's other cut endings (its deadline,
a reap, a cancel, a give-up) streamed the way a limit's is kept.

Before the turn limit, :func:`warn_near_turn_limit` tells the model once, inside the
running turn, how few tool calls it has left, so a model that writes its answer last
can write it before the limit ends the run.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED
from kiro_crew.context_management import apply_completion_keep
from kiro_crew.deny_notice import steer_notice_into_refused_turn
from kiro_crew.llm_helpers import usage_has_billing

#: The run is told how many tool calls it has left once this many or fewer remain.
TURN_LIMIT_WARN_CALLS = 3


def turn_limit_warning(turns: int, turn_limit: int) -> str:
    """The notice for the run's *turns*-th own tool call, or ``""`` when that call is
    not the one the run is warned at.

    The warning goes with the call after which at most :data:`TURN_LIMIT_WARN_CALLS`
    remain, or with the first call when the limit is that small, so it is sent once.
    """
    if turns != max(turn_limit - TURN_LIMIT_WARN_CALLS, 1):
        return ""
    left = turn_limit - turns
    limit = f"{turn_limit} tool call{'' if turn_limit == 1 else 's'}"
    calls = (
        "no more tool calls" if left <= 0 else f"{left} more tool call{'' if left == 1 else 's'}"
    )
    return (
        f"[Kiro Crew host notice] This run is limited to {limit}. After the call you just "
        f"made, it can make {calls}. A call past the limit does not run, and the run then "
        "ends with only the text you have already written. Write your final result now, "
        "in your reply, before you run out."
    )


async def warn_near_turn_limit(
    client: Any, turns: int, turn_limit: int, *, log: logging.Logger, run_id: str
) -> bool:
    """Steer :func:`turn_limit_warning` into the running turn when this call carries it.

    Awaited while the call's permission request is still unanswered, as a deny notice
    is, so the turn is in flight and the model reads the notice at its next inference,
    inside the same prompt: no prompt is added and the limit is unchanged. Only a
    harness whose steer reaches the running turn (``supports_refusal_steer``) gets it;
    elsewhere nothing is sent. Best effort: False when nothing was sent.
    """
    notice = turn_limit_warning(turns, turn_limit)
    if not notice or not await steer_notice_into_refused_turn(client, notice):
        return False
    log.info("Subagent %s: told it has %d tool calls left", run_id, turn_limit - turns)
    return True


def keep_limit_partial(info: Any, text: str, mode: str, max_chars: int) -> None:
    """Flag the text a limit stopped as the run's partial, held to the completion keep.

    The parent's completion quotes a failed run's output only when ``info.partial`` is
    set, so without the flag a run stopped at its limit reaches it as the error alone.
    As at the run's own ending, the text loses the steering acks, quoted directive
    markers and ``[OPTIONS:]`` tags and is redacted whole before the keep cuts it, so a
    cut never strands a secret away from the label its redactor reads. With no text
    left, or only whitespace, the result is ``_Partial output._``, not flagged.
    """
    # Imported when a limit is hit: messaging.driver and slack.format load the
    # messaging layer, which this module does not otherwise need.
    from kiro_crew.messaging.driver import strip_steering_markers
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls
    from kiro_crew.session_directive import strip_quoted_markers
    from kiro_crew.slack.format import extract_options

    cleaned = extract_options(strip_quoted_markers(strip_steering_markers(text)))[0]
    info.partial = bool(cleaned.strip())
    info.result = "_Partial output._"
    if info.partial:
        cleaned, _ = redact_exfiltration_urls(cleaned)
        cleaned, _ = redact_credentials(cleaned)
        info.result_truncated = max_chars > 0 and len(cleaned) > max_chars
        info.result = apply_completion_keep(cleaned, mode, max_chars)


def keep_streamed_partial(info: Any, manager: Any) -> None:
    """Keep what a run streamed as its partial when its failed ending left no result.

    A deadline, a reap, a cancel and the overflow and session-not-found give-ups cut a
    run mid-turn, so its output is the text it streamed. It is kept as
    :func:`keep_limit_partial` keeps a limit's, under the manager's completion keep.
    """
    if not info.result and info.streaming_text:
        mode, max_chars = manager._completion_keep, manager._completion_keep_chars
        keep_limit_partial(info, info.streaming_text, mode, max_chars)


async def end_limited_prompt(
    client: Any,
    stream: Callable[[], Any],
    refuse: Callable[[Any], Awaitable[object]],
    usage: Any,
    persist_row: Callable[[Any], None],
    *,
    log: logging.Logger,
    run_id: str,
) -> None:
    """Cancel the prompt a limit stopped, read its stream to the end and settle its usage.

    *stream* is a weak reference to the run's stream, so no frame here holds it. *refuse*
    answers each permission request that arrives, with the limit's bail. The first
    terminal is kept, also when a later read fails. When its usage carries billing and it
    is not ``cancel_unacked``, it is settled and written as the prompt's usage row. A
    cancel that is not ``acked``, a read that fails or ends before the first terminal,
    ``cancel_unacked`` and a terminal with no billing write no row, and the attempt
    settles from the provider's current prompt stats.
    """
    # circular import: kiro_crew.subagent imports subagent_manager while it initialises;
    # by the time a run reaches a limit it is loaded.
    from kiro_crew import subagent as ns

    ended: Any = None
    try:
        try:
            # No wait for the ack here: this run is the stream's one reader.
            acked = await client.cancel(wait_ack_timeout=0) == "acked"
        except Exception:
            log.warning("Subagent %s: the limit's cancel failed", run_id, exc_info=True)
            acked = False
        if acked:
            async for event in stream():
                if event.kind == ns.EVENT_PERMISSION_REQUEST:
                    try:
                        await refuse(event)
                    except Exception:
                        log.exception(
                            "Subagent %s: failed to reject a request after a limit", run_id
                        )
                elif event.kind == ns.EVENT_COMPLETE and ended is None:
                    ended = event
    except Exception:
        log.warning(
            "Subagent %s: finishing the limit's prompt failed (%s)",
            run_id,
            "no terminal" if ended is None else "after its terminal",
            exc_info=True,
        )
    finally:
        billed = getattr(ended, "usage", None)
        if (
            billed is not None
            and getattr(ended, "stop_reason", "") != STOP_REASON_CANCEL_UNACKED
            and usage_has_billing(billed)
        ):
            usage.settle(ended)
            persist_row(ended)
        else:
            usage.settle()
