"""How ``SlackRenderer`` delivers a reply that has no stream to ride.

A top-level reply in a single-session DM, or one whose stream Slack refused,
shows a placeholder and is sealed into it with ``chat.update``. Two things set
that path apart from the stream, and both are handled here:

* Grammar. The stream's ``markdown_text`` renders Markdown. A ``text`` field is
  mrkdwn, and ``chat.update`` reads it under ``parse=client``, so the model's
  links and emphasis would show raw. The placeholder and every reply part go out
  as one ``markdown`` block instead, which renders the way the stream does, with
  the same text kept in ``text`` for notifications.
* Delivery. The edit carries the whole answer, and Slack can refuse any edit
  (``edit_window_closed``, ``cant_update_message``, ``ratelimited``, ...). A
  refused edit posts the reply as its own message, so it never takes the answer
  with it. Only a refusal does, read by the rule proactive sends use
  (``_slack_rejected_outright``, plus ``_slack_rate_limited``): after a
  transport error, a 5xx or an ``internal_error`` / ``fatal_error`` answer the
  edit may have landed, and posting after it would show the answer twice.

A sender that posts a whole reply as new messages, with no stream or placeholder
(a dashboard reply mirrored or backfilled into its thread, an auto-nudge or
sub-agent reply, a cron's follow-up response), posts it with
:func:`post_reply_text`: mrkdwn text, or ``markdown`` blocks when the reply
holds a table, since mrkdwn has none. The native turn's ``chat.update`` edits
(``handler_runtime/stream.py``) put such a reply in with :func:`edit_into_markdown`.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Callable

from slack_sdk.errors import SlackApiError

from kiro_crew.slack.client import SlackClientOps
from kiro_crew.slack.format import SLACK_MSG_LIMIT, markdown_table_parts, render_for_slack

logger = logging.getLogger(__name__)

#: Posted in the place of a reply part Slack never took (Telegram's
#: ``_LOST_PART_NOTICE``), so a reply with a hole does not read as complete.
LOST_PART_NOTICE = "Part of this reply may not have been delivered."

#: A whole channel-wide or user-group ping token: ``<!channel>``, ``<!here>``,
#: ``<!everyone>`` and ``<!subteam^ID>``, each with or without a ``|label``. Only a
#: complete token matches, so text that merely starts the same way (a regex
#: ``(?<!channel)``, ``<!DOCTYPE html>``, ``<!date^...>``) and user mentions
#: ``<@U...>`` are left alone.
_BROADCAST_TOKEN = re.compile(
    r"<!(?=(?:channel|here|everyone|subteam\^[A-Z0-9]+)(?:\|[^<>]*)?>)", re.IGNORECASE
)


def _defang_broadcast(text: str) -> str:
    """*text* with every broadcast and user-group ping broken by a zero-width space.

    Slack shows ``<\u200b!here>`` as written and notifies no one, the form the shared
    display sink (``messaging.renderer.display_safe``) writes. Runs on the text as it
    is sent, after the caller's credential redaction, so the inserted space can never
    split a credential the redactor would have matched. Idempotent.
    """
    return _BROADCAST_TOKEN.sub("<\u200b!", text)


def markdown_blocks(text: str) -> list[dict]:
    """*text* as one Block Kit ``markdown`` block."""
    return [{"type": "markdown", "text": text}]


async def _update_markdown(slack: SlackClientOps, channel: str, ts: str, text: str) -> None:
    """Edit message *ts* into *text*, in ``text`` and one ``markdown`` block, pings defanged."""
    text = _defang_broadcast(text)
    await slack.update_message(channel, ts, text, markdown_blocks(text))


async def post_markdown(
    slack: SlackClientOps, channel: str, text: str, thread_ts: str | None
) -> str:
    """Post *text* as a ``markdown`` block, pings defanged; returns the new message's ts."""
    text = _defang_broadcast(text)
    return await slack.post_blocks(channel, markdown_blocks(text), text, thread_ts)


async def seal_placeholder(
    slack: SlackClientOps, channel: str, ts: str | None, text: str, thread_ts: str | None
) -> None:
    """Replace placeholder *ts* with *text*, or post *text* if Slack refuses the edit.

    With no placeholder (*ts* None: Slack refused that post too) *text* is posted.
    The post waits out Slack's 429s (``retry.post_answer``). Raises when the edit
    fails any other way, or the post fails too.
    """
    from kiro_crew.slack.retry import post_answer

    if ts is None:
        await post_answer(lambda: post_markdown(slack, channel, text, thread_ts))
        return
    try:
        await _update_markdown(slack, channel, ts, text)
    except SlackApiError as exc:
        from kiro_crew.dashboard.handlers.messaging import (
            _slack_rate_limited,
            _slack_rejected_outright,
        )

        if not (_slack_rejected_outright(exc) or _slack_rate_limited(exc)):
            raise
        logger.warning("Slack refused the reply edit; posting the reply instead", exc_info=True)
        await post_answer(lambda: post_markdown(slack, channel, text, thread_ts))


async def post_continuation(
    slack: SlackClientOps, channel: str, part: str, thread_ts: str | None, *, index: int
) -> bool:
    """Post overflow part *index* of a reply; True when it landed.

    Parts go out back to back, faster than Slack's per-channel
    ``chat.postMessage`` limit, so a long reply can be refused with a 429 in
    the middle. A 429 posted nothing, so the part waits Slack's ``Retry-After``
    (1 s when absent, capped at ``_MAX_RETRY_AFTER_SECS``) and is posted once
    more. Any other failure is not retried: after a transport error or a 5xx
    the part may have landed. A part that still fails is logged at WARNING and
    leaves :data:`LOST_PART_NOTICE` in its place, so the later parts do not
    read as a complete reply. The notice goes out under the same rule, and
    after a 429 on the part it first waits that 429's ``Retry-After``: posted
    at once, it would land in the window that just refused the part. Never
    raises, except on cancellation.
    """
    from kiro_crew.dashboard.handlers.messaging import _slack_rate_limited

    failure = await _post_retrying_429(slack, channel, part, thread_ts)
    if failure is None:
        return True
    logger.warning(
        "slack: continuation part %d of the reply in %s was not delivered (%s)",
        index,
        channel,
        type(failure).__name__,
    )
    if _slack_rate_limited(failure):
        await _wait_retry_after(failure)
    notice_failure = await _post_retrying_429(slack, channel, LOST_PART_NOTICE, thread_ts)
    if notice_failure is not None:
        logger.warning(
            "slack: the lost-part notice for part %d in %s was not delivered either (%s)",
            index,
            channel,
            type(notice_failure).__name__,
        )
    return False


async def _wait_retry_after(exc: BaseException) -> float:
    """Wait 429 *exc*'s ``Retry-After`` (1 s when absent, at most ``_MAX_RETRY_AFTER_SECS``).

    Returns the seconds waited.
    """
    from kiro_crew.slack.retry import _MAX_RETRY_AFTER_SECS, _retry_after_secs

    asked = _retry_after_secs(exc)
    wait = min(1.0 if asked is None else asked, _MAX_RETRY_AFTER_SECS)
    await asyncio.sleep(wait)
    return wait


async def _post_retrying_429(
    slack: SlackClientOps, channel: str, text: str, thread_ts: str | None
) -> Exception | None:
    """Post *text*, once more after ``Retry-After`` on a 429; the last failure, or None."""
    from kiro_crew.slack.retry import post_after_rate_limit

    try:
        await post_after_rate_limit(lambda: post_markdown(slack, channel, text, thread_ts))
        return None
    except Exception as exc:
        return exc


async def edit_into_markdown(
    slack: SlackClientOps, channel: str, ts: str, parts: list[str], thread_ts: str | None
) -> bool:
    """Edit message *ts* into ``markdown`` block *parts[0]*, then post the rest below it.

    Raises when the edit fails. True when every later part landed too; one that
    fails is skipped, as a reply's overflow is.
    """
    await _update_markdown(slack, channel, ts, parts[0])
    landed = True
    for part in parts[1:]:
        try:
            await post_markdown(slack, channel, part, thread_ts)
        except Exception:
            logger.debug("Failed to post a table reply's continuation", exc_info=True)
            landed = False
    return landed


async def post_reply_text(
    slack: SlackClientOps,
    channel: str,
    text: str,
    thread_ts: str | None,
    *,
    limit: int = SLACK_MSG_LIMIT,
    prefix: str = "",
    redactor: Callable[[str], str] | None = None,
) -> None:
    """Post a reply's *text* so that Slack draws the tables it holds.

    mrkdwn has no table, so :func:`render_for_slack` writes one as bullets. A
    reply :func:`markdown_table_parts` cuts into parts goes out as ``markdown``
    blocks instead; any other reply, one the redactor changes included, is
    posted as that text, cut at *limit*. A block Slack refuses is posted as
    text, so a refusal costs no reply.

    *prefix* starts every post: on the first line of a text part, and on a line
    of its own above a Markdown part, where a table or a heading has to start
    its line to be drawn. *redactor* reaches both renderers, which default to
    the platform redactor.
    """

    async def _post_text(body: str) -> None:
        # The defang runs on each part as rendered (after its redaction) and adds one
        # character per ping, so a part that lands over *limit* is cut again with
        # that much less room.
        budget = limit
        while True:
            parts = [
                _defang_broadcast(part)
                for part in render_for_slack(body, limit=budget, prefix=prefix, redactor=redactor)
            ]
            over = max((len(part) for part in parts), default=0) - limit
            if over <= 0 or budget <= 1:
                break
            budget = max(1, budget - over)
        for part in parts:
            await slack.post_message(channel, part, thread_ts)

    table_parts = markdown_table_parts(text, redactor=redactor)
    if not table_parts:
        await _post_text(text)
    lead = f"{prefix.rstrip()}\n\n" if prefix else ""
    for part in table_parts:
        try:
            await post_markdown(slack, channel, lead + part, thread_ts)
        except SlackApiError as exc:
            from kiro_crew.dashboard.handlers.messaging import _slack_rejected_outright

            if not _slack_rejected_outright(exc):
                raise
            logger.warning("Slack refused a table block; posting it as text", exc_info=True)
            await _post_text(part)
