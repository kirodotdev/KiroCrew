"""A text reply into the conversation a channel message came from goes free.

The recorded decision (``docs/decisions``, a Bot is like a person): when
someone the Bot listens to messages it, a text reply into that same conversation
needs no approval, whatever the turn's trust. Everything else the turn does (a file,
an edit, a reaction, a read, another server's tool, a reply anywhere else) keeps
today's rule.

The mark is the host's, never the text's or the model's. ``boot.deliver`` names
``(server, bot, conversation)`` for a plain message the Bot's server received from
someone the Bot listens to (``boot.heard``): live, or read back after a restart. A
reaction, a button press or any other event carries none. A turn holds the messages
of one destination only: a queue drain ends a merge where the next entry's
destination differs (``slot_queue_repository``), so a turn has one mark or none,
carried in memory only (a restart or an edit drops it, and the reply asks). The
host never steers a channel message into a running turn, and a dashboard steer adds
nothing. A turn no channel message started (a typed message, a wake, a cron, a
sub-agent) has none, so it asks as today.

The reply is matched against the facade the ASKING client mounted under the alias
the call names (:func:`mounted_facades`): never a server of the chat's own spec
that holds the alias, and never a cache that may lag a rebuilt spec.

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

#: ``(server, bot, conversation)``: where a channel message came from.
Mark = tuple[str, str, str]


def mounted_facades(client: Any) -> dict[str, tuple[str, str]]:
    """``{alias: (server, bot)}`` for each channel facade *client*'s session mounted.

    Read from what the session was sent, never from a spec read again: the final
    ``mcpServers`` array a KAS session's handle recorded (``record_mcp_launches``:
    where KAS hoists the servers), the agent entry the session runs now (its
    ``kas_registered_agents``), and the array a session-array client was sent
    (``AcpClient._session_mcp_cache``, never resolved here). An entry KAS starts
    through Crew's launcher is read from its launch snapshot, and only when it is
    exactly the launcher entry Crew wrote (``kas_env_launch.launched_from``). A
    facade counts only for this gateway's data home (``bot_grant.facade_of``). A
    harness that hands none of these (pi's handoff) mounts none here, so its
    replies ask. Blocking (a launch snapshot is read).
    """
    from kiro_crew.acp.kas_agents import active_registered_entry
    from kiro_crew.acp.kas_env_launch import launched_from
    from kiro_crew.channel_host.bot_grant import facade_of
    from kiro_crew.config.paths import data_home

    home = str(data_home())
    runtime = getattr(client, "_client", None)
    named: list[tuple[Any, Any]] = []
    for holder in (client, runtime):
        for source in (
            getattr(getattr(holder, "_handle", None), "_mcp_wire_servers", None),
            getattr(holder, "_session_mcp_cache", None),
        ):
            for element in source if isinstance(source, list) else ():
                named.append((element.get("name") if isinstance(element, dict) else None, element))
    entries = getattr(client, "kas_registered_agents", None)
    if isinstance(entries, list) and entries:
        agent = getattr(client, "kas_projected_agent", "")
        mode = getattr(client, "kas_active_mode_id", "")
        entry = active_registered_entry(
            entries, agent if isinstance(agent, str) else "", mode if isinstance(mode, str) else ""
        )
        servers = entry.get("mcpServers") if isinstance(entry, dict) else None
        named.extend(servers.items() if isinstance(servers, dict) else ())
    out: dict[str, tuple[str, str]] = {}
    for alias, raw in named:
        if isinstance(alias, str) and (facade := facade_of(launched_from(raw) or raw, home)):
            out[alias] = facade
    return out


def allows(marks: Collection[Mark], event: Any, mounted: dict[str, tuple[str, str]]) -> bool:
    """Whether *event* is a text reply into the conversation of one of *marks*,
    through the facade of that mark's server and Bot as *mounted* names it.

    Only a call whose server and tool the client verified (``mcp_identity_trusted``),
    with trusted, unredacted arguments, made by the turn's own agent: a sub-agent's
    call is not the turn's reply. Fails closed on anything missing.
    """
    if not marks:
        return False
    alias = getattr(event, "mcp_server_name", "") or ""
    if getattr(event, "mcp_identity_trusted", False) is not True or not alias:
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
    facade = mounted.get(alias)
    if facade is None:
        return False
    from kiro_crew.agent_sdk import mcp_call_arguments

    # Through the harness envelopes too (Codex's ``{server, tool, arguments}``), read
    # only when the envelope names this same tool.
    conversation = mcp_call_arguments(event, alias, event.tool_name).get("conversation")
    return isinstance(conversation, str) and (*facade, conversation) in marks


def marks(raw: Any) -> frozenset[Mark]:
    """The well-formed ``(server, bot, conversation)`` marks in *raw*; anything else is
    dropped."""
    if not isinstance(raw, (set, frozenset, list, tuple)):
        return frozenset()
    return frozenset(
        (m[0], m[1], m[2])
        for m in raw
        if isinstance(m, tuple) and len(m) == 3 and all(isinstance(x, str) and x for x in m)
    )
