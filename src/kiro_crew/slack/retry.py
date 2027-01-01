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

from kiro_crew import platform_compat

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

#: What a wait inside a cron run leaves before the run's deadline: the next send, and
#: the notice that it was refused.
_RUN_END_MARGIN_SECS = 10.0

#: How often an approval card that waits out a 429 looks whether it is still wanted.
_CARD_LOOK_SECS = 1.0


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


def retry_wait_secs(limited: BaseException) -> float:
    """The wait 429 *limited* asks for: 1 s when absent, at most ``_MAX_RETRY_AFTER_SECS``."""
    asked = _retry_after_secs(limited)
    return min(1.0 if asked is None else asked, _MAX_RETRY_AFTER_SECS)


def _outlasts_cron_run(secs: float) -> bool:
    """Whether a wait of *secs* would reach the deadline of the cron run this is part of.

    That deadline cancels the run, so waiting into it turns finished work into a
    timeout: the caller reports the refused post instead. False outside a cron run, and
    in what outlives one.
    """
    from kiro_crew.cron_service.claims import RUN_CLAIM

    own = RUN_CLAIM.get()
    armed = getattr(own[1], "deadline_awake", None) if own is not None else None
    if not isinstance(armed, (int, float)):
        return False
    return 0 < armed - platform_compat.awake_now() <= secs + _RUN_END_MARGIN_SECS


async def post_after_rate_limit(post: Callable[[], Awaitable[_T]]) -> _T:
    """Send with *post*, and once more after ``Retry-After`` when Slack answers a 429.

    A 429 is Slack's word that it took nothing, so the second send cannot double the
    message. Any other failure may have been posted, so it is raised at once, as is a
    429 whose wait would end the cron run (:func:`_outlasts_cron_run`).
    """
    from kiro_crew.dashboard.handlers.messaging import _slack_rate_limited
    from kiro_crew.slack.no_stream_reply import _wait_retry_after

    try:
        return await post()
    except Exception as exc:
        if not _slack_rate_limited(exc) or _outlasts_cron_run(retry_wait_secs(exc)):
            raise
        limited = exc
    await _wait_retry_after(limited)
    return await post()


async def post_answer(
    post: Callable[[], Awaitable[_T]],
    *,
    carries_answer: bool = True,
    stopped: Callable[[], bool] | None = None,
    look_secs: float = math.inf,
) -> _T:
    """Send what carries a turn's answer with *post*, waiting out Slack's 429s.

    For the message whose refusal leaves the reader without the reply, or without its
    choices. As :func:`post_after_rate_limit`, but sent again until
    ``ANSWER_PATIENCE_SECS`` have passed, at least a second apart. With *carries_answer*
    False (a footer with no choices, an overwrite of a reply already shown) it is sent once.
    *stopped* is asked after each wait, and every *look_secs* in it: once true, the 429 is
    raised and nothing is sent.
    """
    from kiro_crew.dashboard.handlers.messaging import _slack_rate_limited

    give_up = platform_compat.awake_now() + ANSWER_PATIENCE_SECS
    while True:
        try:
            return await post()
        except Exception as exc:
            secs = max(1.0, retry_wait_secs(exc))
            if (
                not carries_answer
                or not _slack_rate_limited(exc)
                or platform_compat.awake_now() >= give_up
                or _outlasts_cron_run(secs)
            ):
                raise
            limited = exc
        while secs > 0:
            step = min(secs, look_secs)
            await asyncio.sleep(step)
            secs -= step
            if stopped is not None and stopped():
                raise limited


async def post_card(
    post: Callable[[], Awaitable[_T]], *, unwanted: Callable[[], bool] | None = None
) -> _T | None:
    """Send an approval card with *post*, waiting out Slack's 429s as :func:`post_answer` does.

    Sent again only after a 429, so Slack never shows the card twice. ``None``, with no
    card sent, once *unwanted* says during a wait that nobody is to answer it any more: it
    was answered elsewhere, or a Stop ended its turn. That is no answer; the caller has it.
    """
    from kiro_crew.dashboard.handlers.messaging import _slack_rate_limited

    try:
        return await post_answer(post, stopped=unwanted, look_secs=_CARD_LOOK_SECS)
    except Exception as exc:
        if unwanted is not None and _slack_rate_limited(exc) and unwanted():
            return None
        raise
