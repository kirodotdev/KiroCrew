"""The words on the transport Slack approval card: which tool, where, why, and with what.

:func:`kiro_crew.slack.renderer.build_approval_blocks` owns the card's buttons and
the token each one carries; this module owns only the text drawn above them, so
nothing a click is routed by depends on it.

Every string reaching here but the MCP identity is model-authored and must already
be display-safe (redacted against what Slack renders); :func:`bounded_scan` runs
that scan over only as much of each string as the card can show. The one exception
is a tool input :func:`shown_input` finds hidden, which it passes unscanned and
the card never draws. The identity is
the trusted ``_meta.kiro`` server and tool, drawn by the native card's own
:func:`kiro_crew.slack.handler.mcp_identity_text`, so the two cards name a server
the same way.

What this module adds is safety against Slack's mrkdwn PARSER, a separate
hazard: ``<!channel>`` in a tool argument notifies a whole channel the moment the
card posts, and three backticks inside the arguments close the code fence early
and hand the rest to the parser as markup. It also keeps each text under Slack's
per-block limit, since a card over it is refused whole and the approver sees
nothing at all.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.messaging.approval import INPUT_HIDDEN
from kiro_crew.messaging.approval_scan import (  # noqa: F401 (re-exported)
    _BACKTICK_PAIR_RE,
    _SCAN_CHARS,
    _has_hidden_chars,
    bounded_scan,
)
from kiro_crew.messaging.display_safety import strip_ansi
from kiro_crew.slack.format import escape_mrkdwn
from kiro_crew.slack.handler import (
    _SLACK_SECTION_TEXT_LIMIT,
    _TRUNCATION_MARKER,
    mcp_identity_text,
)


def _cut(text: str, marker: str) -> str:
    """*text* bounded to the section limit, ending in *marker* when it was cut.

    The cut backs off an entity it would split, so an escaped ``&amp;`` never
    shows as a stray ``&am``.
    """
    if len(text) <= _SLACK_SECTION_TEXT_LIMIT:
        return text
    head = text[: _SLACK_SECTION_TEXT_LIMIT - len(marker)]
    amp = head.rfind("&")
    if amp != -1 and ";" not in head[amp:]:
        head = head[:amp]
    return head + marker


def input_is_hidden(tool_input: str) -> bool:
    """Whether a card shows :data:`INPUT_HIDDEN` in place of *tool_input*.

    True for a control or format character, such as a bidi override, that would make
    the code block read other than what the tool gets. A CRLF line break counts as
    the line break it is, and so does a carriage return that ends the text (an insert's
    diff ends on its last line's own, and the display scan's bound can cut a CRLF in two),
    so an edit of a CRLF file still shows.
    """
    return _has_hidden_chars(tool_input.removesuffix("\r").replace("\r\n", "\n"))


def shown_input(tool_input: str, scan: Callable[[str], str]) -> str:
    """The *tool_input* a card is given: *scan* of its bounded head, or *tool_input* itself
    when :func:`input_is_hidden`, which the card then draws as :data:`INPUT_HIDDEN`.

    Tested as the scan's first step (``strip_ansi``, colour escapes only) leaves it,
    before the steps that can drop the very character that hides it: the rendered form
    of a markup-split key drops format characters.
    """
    if input_is_hidden(strip_ansi(tool_input)):
        return tool_input
    return bounded_scan(tool_input, scan)


def input_hidden_block() -> dict[str, Any]:
    """The section a card draws in place of an input :func:`input_is_hidden` holds."""
    return {"type": "section", "text": {"type": "mrkdwn", "text": INPUT_HIDDEN}}


def approval_header_text(title: str) -> str:
    """The card's first line, naming the tool *title* asks about."""
    return f"🔧 Approve tool *{_cut(escape_mrkdwn(title), '…')}*?"


def approval_detail_blocks(
    purpose: str, tool_input: str, mcp_identity: tuple[str, str] = ("", "")
) -> list[dict[str, Any]]:
    """The blocks between the card's header and its buttons.

    A context line naming the MCP server and tool when *mcp_identity* (the trusted
    ``(server, tool)`` pair) names a server, a context line with *purpose* when the
    tool declared one, then *tool_input* in a code block, or the :data:`INPUT_HIDDEN`
    line when :func:`input_is_hidden`. An empty *tool_input* draws no block: ``""``
    means the provider sent no detail, not that the tool takes no arguments, and an
    empty fence would claim the latter.
    """
    blocks: list[dict[str, Any]] = []
    identity = mcp_identity_text(*mcp_identity)
    if identity:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": identity}]})
    if purpose.strip():
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"_{_cut(escape_mrkdwn(purpose), '…')}_"}],
            }
        )
    if tool_input.strip() and input_is_hidden(tool_input):
        blocks.append(input_hidden_block())
    elif tool_input.strip():
        detail = _BACKTICK_PAIR_RE.sub("`\u200b", escape_mrkdwn(tool_input))
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"```\n{_cut(detail, _TRUNCATION_MARKER)}\n```"},
            }
        )
    return blocks


def approval_notice_blocks(notice: str) -> list[dict[str, Any]]:
    """The host's warning line above the buttons (``Renderer.prompt_notice``); none for ``""``.

    Host-written, never model text, so it takes only the mrkdwn escape.
    """
    if not notice:
        return []
    return [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f":warning: {escape_mrkdwn(notice)}"},
        }
    ]
