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

import logging
from typing import Callable

from slack_sdk.errors import SlackApiError

from kiro_crew.slack.client import SlackClientOps
from kiro_crew.slack.format import SLACK_MSG_LIMIT, markdown_table_parts, render_for_slack

logger = logging.getLogger(__name__)


def markdown_blocks(text: str) -> list[dict]:
    """*text* as one Block Kit ``markdown`` block."""
    return [{"type": "markdown", "text": text}]


async def post_markdown(
    slack: SlackClientOps, channel: str, text: str, thread_ts: str | None
) -> str:
    """Post *text* as a ``markdown`` block; returns the new message's ts."""
    return await slack.post_blocks(channel, markdown_blocks(text), text, thread_ts)


async def seal_placeholder(
    slack: SlackClientOps, channel: str, ts: str, text: str, thread_ts: str | None
) -> None:
    """Replace placeholder *ts* with *text*, or post *text* if Slack refuses the edit.

    Raises when the edit fails any other way, or the post fails too.
    """
    try:
        await slack.update_message(channel, ts, text, markdown_blocks(text))
    except SlackApiError as exc:
        from kiro_crew.dashboard.handlers.messaging import (
            _slack_rate_limited,
            _slack_rejected_outright,
        )

        if not (_slack_rejected_outright(exc) or _slack_rate_limited(exc)):
            raise
        logger.warning("Slack refused the reply edit; posting the reply instead", exc_info=True)
        await post_markdown(slack, channel, text, thread_ts)


async def edit_into_markdown(
    slack: SlackClientOps, channel: str, ts: str, parts: list[str], thread_ts: str | None
) -> bool:
    """Edit message *ts* into ``markdown`` block *parts[0]*, then post the rest below it.

    Raises when the edit fails. True when every later part landed too; one that
    fails is skipped, as a reply's overflow is.
    """
    await slack.update_message(channel, ts, parts[0], markdown_blocks(parts[0]))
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
        for part in render_for_slack(body, limit=limit, prefix=prefix, redactor=redactor):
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
