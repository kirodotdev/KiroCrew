"""The Runtime Fabric's pre-output re-send (``TurnDriver``). Loads only on.

A channel turn opts in by passing ``still_due`` (``dispatch_recovery.turn_still_due``,
``None`` with the fabric off). Then a throttle or a 5xx before any output, or a session
another engine process holds, is re-sent after a wait, while the turn is still due
(messaging.md, "Re-send").
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from typing import Any

from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_CANCELLED,
)
from kiro_crew.agent_sdk.turn_events_fabric import (
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CONSUMED,
    AcpEvent,
)
from kiro_crew.messaging.alternation_echo import drop_echo
from kiro_crew.prompt_segments import text_only_except

# The provider events a person sees (``dispatch._EMITTED_KINDS`` and a thought): after
# one, nothing is re-sent.
_SEEN = frozenset({EVENT_TEXT_CHUNK, EVENT_THINKING_CHUNK, EVENT_TOOL_CALL})
_SEEN |= {EVENT_PERMISSION_REQUEST, EVENT_STEER_CONSUMED}


class _NotDue(Exception):
    """``still_due`` answered False before a re-send or under its write lock."""


async def wait_while_due(delay: float, still_due: Callable[[], bool]) -> bool:
    """Sleep *delay* in slices of at most 1 s; False as soon as *still_due* says so."""
    while delay > 0 and still_due():
        await _sleep(min(delay, 1.0))
        delay -= 1.0
    return still_due()


_sleep = asyncio.sleep  # the wait before a re-send; tests replace it


async def drop_failed_prompt(provider: Any, exc: BaseException, key: str) -> bool:
    """Before a re-send: *exc* teaches the learned cap (only a throttle can), as each
    dashboard retry does, then the backend drops the failed prompt. False when it did
    not: then nothing is re-sent, so the model never reads the prompt twice."""
    # Read at call time, as its other callers do (``turn_stream``, ``turn_off_cap``).
    from kiro_crew.learned_throttle_cap import account_of, teach_from_throttle

    teach_from_throttle(exc, key=key, account=account_of(provider))
    with contextlib.suppress(Exception):  # the dashboard's recovery._discard_unanswered_attempt
        return await provider.discard_unanswered_prompt() is True
    return False


async def resend_events(driver: Any, message: str) -> AsyncIterator[Any]:
    """*driver*'s prompt events, a throttle, a 5xx or a held session before output re-sent
    while due."""
    # Bound here, not at module scope, for the reason ``TurnDriver._drive`` gives: each
    # of these imports ``kiro_crew.acp``, which imports this package while it initialises.
    from kiro_crew import llm_helpers as be
    from kiro_crew.agent_sdk.drivers.acp_vocab import continue_timed_out_calls

    still_due: Callable[[], bool] = getattr(driver, "still_due")
    gated = {} if driver.prompt_gate is None else {"prompt_gate": driver.prompt_gate}
    resends, opened, delay = 0, 0, 0.0

    def resend_gate() -> None:  # a re-send's prompt_gate: under the write lock, no await
        if driver.prompt_gate is not None:
            driver.prompt_gate()
        if not still_due():
            raise _NotDue

    def open_prompt(prompt: str) -> Any:
        nonlocal opened
        opened += 1
        kwargs = {"prompt_gate": resend_gate} if resends else gated
        stream = driver.provider.stream(text_only_except(prompt, driver.staged_paths), **kwargs)
        return stream if opened == 1 else drop_echo(stream)

    while True:
        emitted, opened = False, 0
        try:  # a re-send waits, then asks the due rule before it opens a prompt
            if resends and not await wait_while_due(delay, still_due):
                raise _NotDue
            async for event in continue_timed_out_calls(open_prompt, message, late=driver.cards):
                emitted = emitted or event.kind in _SEEN
                yield event
            return
        except _NotDue:  # a Stop or /new since the claim: end as a Stop ends a live turn
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
            return
        except Exception as exc:
            cause = "" if emitted else be.acp_error_resume_cause(exc)
            # Another process holds the session: the engine took nothing, so it has none to drop.
            held = not emitted and getattr(exc, "held_elsewhere", False) is True
            if not (cause or held) or resends >= be.TRANSIENT_RETRIES:
                raise
            key = driver.audit_session_key
            if cause and not await drop_failed_prompt(driver.provider, exc, key):
                raise
            resends += 1
            curve = be.throttle_retry_delay if cause == "throttle" else be.transient_retry_delay
            delay = curve(resends)


class _MapSnapshot:
    """One moment of a ``SessionMap``'s rows, as ``max_generation`` reads them."""

    def __init__(self, rows: dict[str, Any]) -> None:
        self._data = dict(rows)  # one step under the GIL: no writer moves it meanwhile

    def max_generation(self, bucket: str) -> int:
        from kiro_crew.session_map import SessionMap

        # The method under its lock decorator, so the rule stays the map's own.
        return int(getattr(SessionMap.max_generation, "__wrapped__")(self, bucket))


def conversation_generation_now(sessions: Any, session_key: str) -> int:
    """``dispatch_recovery.session_conversation_generation`` without the map's lock, for the
    reads a waiting re-send repeats on the event loop: a worker thread's ``batched_save`` holds
    that lock through its disk write. ``/new`` reserves its generation on the loop, so a
    read there sees it whole."""
    from kiro_crew.messaging.dispatch import session_conversation_generation
    from kiro_crew.session_map import SessionMap

    live = getattr(sessions, "_session_map", None)
    if isinstance(live, SessionMap):
        sessions = _MapSnapshot(live._data)
    return session_conversation_generation(sessions, session_key)
