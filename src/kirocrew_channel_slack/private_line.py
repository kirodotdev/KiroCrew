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
search, a notification and an event row carry, is :data:`STAND_IN`.
:func:`kiro_crew.channel_host.private_line.without_lines` takes the block out of what the
read tools answer and out of the relay's journal, and :func:`check_edit` keeps the Bot from
editing the message, which has the same Slack author as its own posts. Both go by the
block's name, never by what the line looks like. Slack opens no link in the line for a
preview, which could use up a one-time link, and takes up to 3,000 characters in such a
block. Anywhere else it is ``chat.postEphemeral``, which only the named person sees and no
history holds, and with nobody named it is refused. The Guard asks the policy about
``conversation`` first, as for every tool.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew.channel_host.private_line import MARK, holds_line
from kirocrew_channel_kit.guard import AUDIENCE, AUDIENCE_UI, Keys, request_headers

TOOL = "post_private_line"
#: What the message says anywhere its blocks are not shown.
STAND_IN = "Kiro Crew sent you a private message."


async def check_edit(
    web_call: Callable[..., Awaitable[Any]], conversation: str, message_id: str
) -> None:
    """Refuse a bot's edit of a line. Slack is asked, so a restart forgets none.

    Only a direct message's history holds one. Its id starts with ``D``, and
    ``chat.update`` takes no user id in its place. Slack answers the id of a message in a
    thread with that message alone, and the first message's with its thread. An answer
    without exactly *message_id* does not show what the edit would change: refused too."""
    if not conversation.startswith("D"):
        return
    r = await web_call("conversations.replies", channel=conversation, ts=message_id, limit=1)
    said = [m for m in r.get("messages", []) if m.get("ts") == message_id]
    if not said:
        raise ToolError("Slack shows no message with that message_id here, so it was not edited")
    if holds_line(said):
        raise ToolError("Kiro Crew wrote that message, so this bot cannot edit it")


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
