"""A bot's text as Slack Block Kit ``markdown`` blocks.

A ``markdown`` block renders standard Markdown, tables included, where a plain
``text`` field is Slack's own mrkdwn (no tables, no headings, ``*bold*``). Slack caps
all ``markdown`` blocks of one payload at 12,000 characters together, so a longer
text is cut into several posts, each carrying the same part as its ``text``
fallback, which notifications, search and clients without blocks read.
"""

from __future__ import annotations

import re
from typing import Any

#: Slack's cap on the summed ``text`` of every ``markdown`` block in one payload.
MARKDOWN_MAX = 12_000
FORMAT_MARKDOWN = "markdown"
FORMAT_MRKDWN = "mrkdwn"
FORMATS = (FORMAT_MARKDOWN, FORMAT_MRKDWN)
#: Errors Slack gives a block it will not take; the post is then sent as text.
BLOCK_REFUSALS = frozenset({"invalid_blocks", "invalid_blocks_format"})

# A fenced block or an inline code span: link conversion leaves both alone.
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
# mrkdwn's ``<url|label>`` link. Mentions (``<@U…>``), channels (``<#C…>``) and
# ``<!here>`` are Slack entities the block keeps as they are.
_SLACK_LINK = re.compile(r"<((?:https?|mailto):[^|<>\s]+)\|([^<>]+)>")


def check_format(fmt: str) -> str:
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}")
    return fmt


def to_markdown(text: str) -> str:
    """*text* with mrkdwn ``<url|label>`` links rewritten as ``[label](url)``."""

    def links(span: str) -> str:
        return _SLACK_LINK.sub(
            lambda m: "[{}]({})".format(re.sub(r"([\[\]])", r"\\\1", m.group(2)), m.group(1)),
            span,
        )

    out: list[str] = []
    last = 0
    for code in _CODE.finditer(text):
        out.append(links(text[last : code.start()]))
        out.append(code.group(0))
        last = code.end()
    out.append(links(text[last:]))
    return "".join(out)


def split(text: str, limit: int = MARKDOWN_MAX) -> list[str]:
    """*text* cut into parts of at most *limit* characters, at a line break when one fits.

    shortcut: a cut can fall inside a table or a code fence, which then renders
    broken in both parts; cut on block boundaries if long tables become common.
    """
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut + 1 if cut > 0 else limit
        parts.append(text[:cut])
        text = text[cut:]
    if text or not parts:
        parts.append(text)
    return parts


def bodies(text: str, fmt: str) -> list[dict[str, Any]]:
    """The ``chat.postMessage`` bodies, in order, that post *text* in *fmt*."""
    if check_format(fmt) == FORMAT_MRKDWN:
        return [{"text": text}]
    return [
        {"text": part, "blocks": [{"type": "markdown", "text": part}]}
        for part in split(to_markdown(text))
    ]


def update_body(text: str, fmt: str) -> dict[str, Any]:
    """The ``chat.update`` body that rewrites a message as *text* in *fmt*.

    An edit is one message, so a text over the block cap is sent as mrkdwn text.
    A ``text`` sent with no ``blocks`` makes Slack drop the message's old blocks,
    so a block message edited as mrkdwn shows the new text.
    """
    md = to_markdown(text)
    if check_format(fmt) == FORMAT_MRKDWN or len(md) > MARKDOWN_MAX:
        return {"text": text}
    return {"text": md, "blocks": [{"type": "markdown", "text": md}]}
