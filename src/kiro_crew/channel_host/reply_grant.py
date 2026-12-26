"""A text reply into a conversation the turn's channel messages came from goes free.

A Bot is like a person: anyone it listens to may chat with it, and an answer never
waits for someone's yes. So a turn a channel message started may post text back
into that message's conversation without the approval card, whatever the turn's
trust. Everything else the turn does (a file, an edit, a reaction, a read, another
server's tool, a reply anywhere else) keeps today's rule.

The mark is the host's, never the text's or the model's. ``deliver_to_session``
names the conversation of the event its own server took, as an ``(alias,
conversation)`` pair: *alias* is the name the Bot's chat mounts that server's
facade under in that chat's own spec (``bot_grant.alias_for``: never a server of the
spec's own that holds the alias). The turn keeps the set of pairs whose messages
are in it: the started turn's own, and every entry a queue drain joins (carried in
memory only, ``slot_queue_repository.CHANNEL_REPLIES_KEY``, so a restart or an edit
drops it). The host never steers a channel message into a running turn (it waits
for the turn to end), so no steer adds one; a dashboard steer adds nothing and
clears nothing. A turn no channel message
started (a typed message, a wake, a cron, a sub-agent) has an empty set, so it asks
as today, and the set ends with the turn.

``chat_turn.tool_approval`` asks :func:`allows` only after every deny tier,
governance and the hook gate passed the call, then asks the operator's
``confirm_tools`` off the loop and the gate once more with governance failing
closed: a refusal, or a check that could not be evaluated, still wins. A yes turns the
call's ask into an approval that still fires the PreToolUse hooks and writes an
audit row (``tier`` ``channel_reply``). The reply's text is scrubbed on the way out
as every call's is, by the facade (``facade_bridge.ChannelBridge``) and by the
server (``kirocrew_channel_kit.guard.Guard``).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

#: The channel tools that post text into a conversation (Slack's and WeCom's servers).
REPLY_TOOLS = frozenset({"send_message", "reply_in_thread"})
#: The audit tier of a reply this grant approved.
TIER = "channel_reply"

Pair = tuple[str, str]


def allows(replies: Collection[Pair], event: Any) -> bool:
    """Whether *event* is a text reply into a conversation of *replies*.

    Only a call whose server and tool the client verified (``mcp_identity_trusted``),
    with trusted, unredacted arguments, made by the turn's own agent: a sub-agent's
    call is not the turn's reply. Fails closed on anything missing.
    """
    if not replies:
        return False
    server = getattr(event, "mcp_server_name", "") or ""
    if getattr(event, "mcp_identity_trusted", False) is not True or not server:
        return False
    if getattr(event, "tool_name", "") not in REPLY_TOOLS:
        return False
    if getattr(event, "sub_session_id", "") or getattr(event, "native_child_call", False):
        return False
    if getattr(event, "tool_input_redacted", False) or not getattr(
        event, "raw_params_trusted", False
    ):
        return False
    if not isinstance(getattr(event, "raw_tool_params", None), dict):
        return False
    from kiro_crew.agent_sdk import mcp_call_arguments

    # Through the harness envelopes too (Codex's ``{server, tool, arguments}``), read
    # only when the envelope names this same tool.
    conversation = mcp_call_arguments(event, server, event.tool_name).get("conversation")
    return isinstance(conversation, str) and (server, conversation) in replies


def pairs(raw: Any) -> frozenset[Pair]:
    """The well-formed ``(alias, conversation)`` pairs in *raw*; anything else is dropped."""
    if not isinstance(raw, (set, frozenset, list, tuple)):
        return frozenset()
    return frozenset(
        (p[0], p[1])
        for p in raw
        if isinstance(p, tuple) and len(p) == 2 and all(isinstance(x, str) and x for x in p)
    )
