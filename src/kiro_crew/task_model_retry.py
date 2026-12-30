"""Asking the Task Runner's planner and reviewer again after a passing backend error.

A step waits out a throttle by itself (``task_executor.execute_task``). The planning and
review turns answer a failed turn with "no plan" or "not verified" instead, and each of
those can end a run whose work is done. ``stream_and_collect``'s own retry covers a turn
only while no tool ran in it, which a review that reads files is soon past, so the review
turns that one off, and planning does not go through it.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from typing import Any, TypeVar, cast

from kiro_crew.llm_helpers import (
    TRANSIENT_RETRIES,
    acp_error_is_pipe_death,
    acp_error_is_throttle,
    acp_error_is_transient,
    throttle_retry_delay,
    transient_retry_delay,
)
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError

logger = logging.getLogger(__name__)

_Fn = TypeVar("_Fn", bound=Callable[..., Any])


def passes_with_time(exc: BaseException) -> bool:
    """True for a throttle or another transient backend error, not a dead agent process.

    A sandbox refusal is one of this host, whatever words the path in its message holds.
    """
    if isinstance(exc, (SandboxUnavailableError, SandboxCeilingUnsealable)):
        return False
    return acp_error_is_transient(exc) and not acp_error_is_pipe_death(exc)


def retried_when_throttled(turn: _Fn) -> _Fn:
    """Run *turn* again, up to ``TRANSIENT_RETRIES`` times, after an error that passes.

    *turn* takes ``retry_left`` and, while it is true, raises a :func:`passes_with_time`
    error instead of answering it. It opens and resets its own session, so each try starts
    on a fresh one. The last try gets no ``retry_left`` and answers the error itself.
    """

    @functools.wraps(turn)
    async def run(*args: Any, **kwargs: Any) -> Any:
        for attempt in range(1, TRANSIENT_RETRIES + 1):
            try:
                return await turn(*args, **kwargs, retry_left=True)
            except Exception as exc:
                if not passes_with_time(exc):
                    raise
                throttled = acp_error_is_throttle(exc)
                delay = (throttle_retry_delay if throttled else transient_retry_delay)(attempt)
                logger.warning(
                    "%s: backend error, asking again in %.0fs (retry %d/%d): %s",
                    turn.__name__,
                    delay,
                    attempt,
                    TRANSIENT_RETRIES,
                    exc,
                )
            await asyncio.sleep(delay)
        return await turn(*args, **kwargs)

    return cast(_Fn, run)
