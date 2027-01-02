"""One line to one person, for Kiro Crew itself only.

One tool, :data:`TOOL`, for the UI audience (``CHANNEL_UI_KEYS``): the channel host calls it
with its UI key (``ChannelHost.ui_call``) when the edition's message gate has to tell the
sender of a message what to do before the Bot hears them
(``kiro_crew.channel_host.message_gate``). No bot sees it or can call it
(:class:`~kirocrew_channel_kit.guard.Guard`), so its text is Kiro Crew's own and passes no
text scrub, which would cut the link in it.

The line is never public. In a one-to-one direct message it is a plain message, which stays
in the history there, is found by a search and comes back as an event. The Bot must not get
it, so the line is in one block named :data:`MARK`, and the message's ``text``, which a
search, a notification and an event row carry, is :data:`STAND_IN`. :func:`without_lines`
takes the block out of what the read tools answer. It goes by the block's name, never by
what the line looks like. Slack opens no link in the line for a preview, which could use up
a one-time link, and takes up to 3,000 characters in such a block. Anywhere else it is
``chat.postEphemeral``, which only the named person sees and no history holds, and with
nobody named it is refused. The Guard asks the policy about ``conversation`` first, as for
every tool.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_kit.guard import AUDIENCE, AUDIENCE_UI, Keys, request_headers

TOOL = "post_private_line"
#: The ``block_id`` of the line. The Rust server (``channel-servers/slack-rs``) has it too.
MARK = "kirocrew_private_line"
#: What the message says anywhere its blocks are not shown.
STAND_IN = "Kiro Crew sent you a private message."


def without_lines(said: Any) -> Any:
    """*said*, messages as Slack answers them, with no private line in it.

    A marked block goes, and so does an attachment that holds one: a message that quotes
    the line. All other text stays, so nobody can hide a message by writing the mark."""
    if isinstance(said, list):
        return [without_lines(item) for item in said]
    if not isinstance(said, dict):
        return said
    return {
        name: (
            [item for item in part if MARK not in json.dumps(item)]
            if name in ("blocks", "attachments") and isinstance(part, list)
            else without_lines(part)
        )
        for name, part in said.items()
    }


def register(mcp: MCPServer[Any], keys: Keys, web_call: Callable[..., Awaitable[Any]]) -> None:
    """Add :data:`TOOL` to *mcp*, for a UI key only. Before ``fill_schemas``.

    *web_call* is the server's own Web API call (``SlackApi.web_call``)."""

    @mcp.tool(
        name=TOOL,
        meta={AUDIENCE: AUDIENCE_UI},
        description="Kiro Crew only: write one line that only one person sees.",
    )
    async def post_private_line(
        ctx: Context, conversation: str, text: str, user: str = "", thread_id: str = ""
    ) -> dict[str, Any]:
        who = keys.lookup(request_headers(ctx))
        if who is None or who[1] != AUDIENCE_UI:
            raise ToolError("this caller is not allowed to use this channel")
        where = {"channel": conversation, "thread_ts": thread_id or None}
        # A Slack one-to-one direct message's id starts with ``D``.
        if conversation.startswith("D"):
            said = {"type": "mrkdwn", "text": text}
            await web_call(
                "chat.postMessage",
                **where,
                text=STAND_IN,
                blocks=[{"type": "section", "block_id": MARK, "text": said}],
                unfurl_links=False,
                unfurl_media=False,
            )
        elif user:
            await web_call("chat.postEphemeral", **where, user=user, text=text)
        else:
            raise ToolError("a line outside a direct message must name the person who sees it")
        return {"ok": True}
