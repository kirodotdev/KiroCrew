"""Shared Slack DM-open retry.

ONE bounded-retry implementation for every DM sender (today: cron delivery
in the Slack gateway) so retryability classification and backoff cannot
drift between callers.  ``open_dm`` is the transient-failure-prone step
(rate limits, 5xx, network blips); ``post_message`` deliberately stays
single-shot at each call site to avoid duplicate DMs, except after a 429,
which posted nothing (:func:`post_after_rate_limit`).
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Optional, TypeVar

import aiohttp
from slack_sdk.errors import SlackApiError

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# Transient-failure classes worth retrying. AsyncWebClient rides on aiohttp,
# whose DNS/connector failures surface as aiohttp.ClientError subclasses (NOT
# ConnectionError) -- without them a transient connector blip abandons the
# DM after one attempt.
_RETRYABLE_EXCEPTIONS = (
    SlackApiError,
    ConnectionError,
    TimeoutError,
    aiohttp.ClientError,
)

#: Ceiling on the wait a 429's ``Retry-After`` header can ask for. Slack names
#: the seconds left in the method's rate-limit window; a retry before then is
#: another 429. The callers are background deliveries (a cron's DM), so a wait of
#: this size is cheap, and the ceiling keeps one header from parking a delivery.
_MAX_RETRY_AFTER_SECS = 30.0

#: How long a turn's finished answer keeps waiting out 429s before it counts as
#: failed. Several threads of one channel that finish together share one
#: ``chat.postMessage`` limit, so one more try is often refused as well. No new wait
#: starts past it, so an answer waits at most this plus ``_MAX_RETRY_AFTER_SECS``.
ANSWER_PATIENCE_SECS = 60.0


def _retry_after_secs(exc: BaseException) -> float | None:
    """The ``Retry-After`` seconds a 429 ``SlackApiError`` carries, else ``None``.

    The header is matched case-insensitively and may arrive as a string or as a
    one-element list. A value that is missing, not a number, negative or not
    finite answers ``None``, so the caller keeps its own back-off.
    """
    if not isinstance(exc, SlackApiError):
        return None
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) != 429:
        return None
    headers = getattr(response, "headers", None)
    if not isinstance(headers, Mapping):
        return None
    for name, value in headers.items():
        if not isinstance(name, str) or name.lower() != "retry-after":
            continue
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        try:
            secs = float(value)
        except (TypeError, ValueError):
            return None
        return secs if math.isfinite(secs) and secs >= 0 else None
    return None


def is_retryable_slack_error(exc: BaseException) -> bool:
    """True when *exc* is worth another attempt rather than treating as final.

    The one classification rule, shared so callers cannot drift (this module's
    whole reason for existing): a ``SlackApiError`` carrying a 4xx other than
    429 is the caller's own fault — a deleted message, a channel we are not in,
    a malformed payload — and will fail identically forever, so retrying it only
    burns quota. Everything else (429, 5xx, DNS/connector blips, timeouts) is
    transient. Anything outside the retryable classes is not a transport failure
    at all and is likewise final.

    A ``SlackApiError`` whose response carries no integer status is treated as
    final: without a status there is nothing to suggest the next attempt would
    differ.
    """
    if not isinstance(exc, _RETRYABLE_EXCEPTIONS):
        return False
    if not isinstance(exc, SlackApiError):
        return True
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if not isinstance(status, int):
        return False
    return status == 429 or status >= 500


async def open_dm_with_retry(
    slack: Any,
    user_id: str,
    *,
    context: str = "",
    max_attempts: int = 3,
) -> Optional[str]:
    """Open a DM channel, retrying transient Slack API errors.

    Retries rate-limits (429), server errors (5xx), and network errors with a
    linear backoff; re-raises immediately on non-retryable client errors (4xx
    except 429) and on the final failed attempt.  A 429 that names a
    ``Retry-After`` waits at least that long (capped at
    ``_MAX_RETRY_AFTER_SECS``), since a retry inside the window is another 429.
    ``context`` labels the WARN logs with the caller (e.g. ``"Cron 'daily-report'"``).
    """
    for attempt in range(1, max_attempts + 1):
        try:
            return await slack.open_dm(user_id)
        except _RETRYABLE_EXCEPTIONS as exc:
            if not is_retryable_slack_error(exc):
                raise
            if attempt < max_attempts:
                delay = float(attempt)
                retry_after = _retry_after_secs(exc)
                if retry_after is not None:
                    delay = max(delay, min(retry_after, _MAX_RETRY_AFTER_SECS))
                logger.warning(
                    "%s: open_dm attempt %d/%d failed, retrying in %.1fs",
                    context or "open_dm",
                    attempt,
                    max_attempts,
                    delay,
                    exc_info=True,
                )
                await asyncio.sleep(delay)
            else:
                raise
    return None  # unreachable but satisfies type checker


async def post_after_rate_limit(post: Callable[[], Awaitable[_T]], *, patience: float = 0.0) -> _T:
    """Send with *post*, and again after ``Retry-After`` when Slack answers a 429.

    Once more by default; with *patience*, until the waits add up to that many
    seconds (each counts for at least one). A 429 is Slack's word that it took
    nothing, so another send cannot double the message. Any other failure may have
    been posted, so it is raised at once.
    """
    from kiro_crew.dashboard.handlers.messaging import _slack_rate_limited
    from kiro_crew.slack.no_stream_reply import _wait_retry_after

    waited = 0.0
    while True:
        try:
            return await post()
        except Exception as exc:
            if not _slack_rate_limited(exc) or (waited and waited >= patience):
                raise
            limited = exc
        waited += max(1.0, await _wait_retry_after(limited))


async def post_answer(post: Callable[[], Awaitable[_T]], *, carries_answer: bool = True) -> _T:
    """Send what carries a turn's answer with *post*, waiting out Slack's 429s.

    For the message whose refusal leaves the reader without the reply, or without its
    choices: :func:`post_after_rate_limit` with ``ANSWER_PATIENCE_SECS``. With
    *carries_answer* False (a footer with no choices, an overwrite of a reply already
    shown) it is sent once.
    """
    if not carries_answer:
        return await post()
    return await post_after_rate_limit(post, patience=ANSWER_PATIENCE_SECS)
