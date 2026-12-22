"""The bot messaging channel MCP server: Kiro Crew's own local chat, one process per crew.

Kiro Crew's channel host starts it and talks to it over Streamable HTTP on
loopback, as it does the Slack server. There is no chat app behind it: the
SQLite store (:mod:`store`) is the chat. Bots reach it with their action key,
Kiro Crew's channel host (its events shim and ``set_posting``) with each bot's
events key, and the Crew API's routes for the Bot page with a UI key.

Membership is the gate: every bot tool checks, against the store and on every
call, that the bot is a member of the channel it names; a person's post or
reaction checks the same. A write's check and its insert share one transaction.

Environment (set by the channel host):

* ``CHANNEL_PORT``, ``CHANNEL_ACCOUNT``.
* ``CHANNEL_STATE_DIR``: holds ``bot_messaging.db``. Required.
* ``CHANNEL_ACTION_KEYS`` / ``CHANNEL_EVENT_KEYS``: JSON ``{key: bot}``.
* ``CHANNEL_UI_KEYS``: JSON ``{key: label}``, the Crew API's keys; the label is
  recorded as who made a channel or changed its members.

* ``CHANNEL_HOST_PID``: the host's pid; the server exits once it is gone
  (``__main__``).

* ``CHANNEL_POSTURE_GATE``: JSON ``{argv, env}``, the command that asks Kiro Crew's
  ``channels.posture`` ceiling whether a conversation may be used (:mod:`posture`).
  Each bot tool call that names a conversation asks it, and ``list_conversations``
  shows only the allowed ones. ``read_history``'s messages go through its text
  scrub (an ``{"args": ...}`` line) before a bot gets them, and are refused when it
  does not answer. Unset (a test), nothing is asked.

Other ``CHANNEL_*`` values the host passes every server (allowed senders, work
dirs, the file gate) are not read: membership replaces the sender list, and bot
messaging v1 has no files.
Tool approvals are answered in the dashboard, as for every channel server.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew.channel_host.events_extension import EventsExtension
from kirocrew_channel_bot_messaging import ui_tools
from kirocrew_channel_bot_messaging.common import (
    HISTORY_MAX,
    READ_ONLY,
    Writer,
    checked_text,
)
from kirocrew_channel_bot_messaging.common import message_id as message_id_of
from kirocrew_channel_bot_messaging.feed import (
    LEGACY_NAME,
    MAX_TIMEOUT_MS,
    STOP_NAME,
    TYPED_NAMES,
    Feed,
    names_for,
)
from kirocrew_channel_bot_messaging.guard import (
    AUDIENCE,
    AUDIENCE_HARNESS,
    AUDIENCE_MODEL,
    Guard,
    Keys,
    Posting,
    only_conversation,
    request_headers,
)
from kirocrew_channel_bot_messaging.posture import PostureGate, parse_gate
from kirocrew_channel_bot_messaging.store import Store

INSTRUCTIONS = (
    "Bot messaging, Kiro Crew's own chat. A conversation is a channel id (your home "
    "channel is home-<you>), as the message you got names it; list_conversations shows "
    "the channels you are in. You can post, "
    "edit your own messages, react and read history, only in channels you are a member "
    "of. A long message reaches you cut short; read_history has it whole. Inbound lines "
    "start with (reaction) or (member) when they are not a message. There are no "
    "threads, files, search or deletes here."
)


#: The most JSON one scrub request carries: well under the gate's 1 MiB line cap
#: (``scrub_gate.MAX_REQUEST``), which a full page of long messages would pass.
SCRUB_BATCH_BYTES = 256 * 1024


def _batches(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """*messages* in order, cut into runs of at most :data:`SCRUB_BATCH_BYTES` of JSON."""
    out: list[list[dict[str, Any]]] = []
    size = 0
    for m in messages:
        n = len(json.dumps(m))
        if not out or size + n > SCRUB_BATCH_BYTES:
            out.append([])
            size = 0
        out[-1].append(m)
        size += n
    return out


def _json_env(env: Mapping[str, str], name: str) -> dict[str, Any]:
    value = json.loads(env.get(name) or "{}")
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object")
    return value


def create_server(env: Mapping[str, str]) -> MCPServer[Any]:
    if not env.get("CHANNEL_STATE_DIR"):
        raise SystemExit("CHANNEL_STATE_DIR is not set")
    state_dir = Path(env["CHANNEL_STATE_DIR"])
    state_dir.mkdir(parents=True, exist_ok=True)
    # shortcut: sqlite3 calls run on the event loop thread; each is a few ms on a
    # local file. Move them to a worker thread if a busy crew makes polls lag.
    store = Store(state_dir / "bot_messaging.db")
    feed = Feed(store, env.get("CHANNEL_ACCOUNT", "default"))
    keys = Keys(
        _json_env(env, "CHANNEL_ACTION_KEYS"),
        _json_env(env, "CHANNEL_EVENT_KEYS"),
        _json_env(env, "CHANNEL_UI_KEYS"),
    )
    schemas: dict[str, tuple[str, frozenset[str]]] = {}
    gate_spec = parse_gate(env.get("CHANNEL_POSTURE_GATE", ""))
    gate = PostureGate(gate_spec) if gate_spec is not None else None

    async def allowed(conversation: str) -> bool:
        assert gate is not None
        return await anyio.to_thread.run_sync(gate.conversation, conversation)

    posting = Posting(allowed if gate is not None else None)

    def harness_bot(headers: Mapping[str, str] | None) -> str:
        # ``Writer.caller`` for the harness audience, from the request's headers.
        who = keys.lookup(headers)
        if who is None or who[1] != AUDIENCE_HARNESS:
            raise ToolError("this caller is not allowed to use this tool")
        return who[0]

    async def events_page(bot: str, name: str, cursor: str, timeoutMs: int) -> dict[str, Any]:
        # One page for the host's events shim, by the ``events_poll`` tool or the
        # SEP-3415 ``events/poll`` method (``events_extension``): the same answer.
        if names_for(name) is None:
            raise ToolError(f"no event {name!r}")
        given = cursor or "0"
        if not (given.isascii() and given.isdigit()) or len(cursor) > 18:
            raise ToolError("cursor must be a number")
        wait = max(0, min(int(timeoutMs), MAX_TIMEOUT_MS)) / 1000
        return await feed.poll(bot, name, int(cursor or 0), wait)

    async def events_listing(headers: Mapping[str, str] | None) -> list[dict[str, Any]]:
        harness_bot(headers)
        listed = [LEGACY_NAME, *sorted(TYPED_NAMES), STOP_NAME]
        return [{"name": n, "delivery": ["poll"]} for n in listed]

    async def events_method_page(
        headers: Mapping[str, str] | None, name: str, cursor: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        bot = harness_bot(headers)
        timeout_ms = arguments.get("timeoutMs", 30_000)
        if not isinstance(timeout_ms, int):
            raise ToolError("arguments.timeoutMs must be a number")
        return await events_page(bot, name, cursor, timeout_ms)

    mcp: MCPServer[Any] = MCPServer(
        "kirocrew-channel-bot-messaging",
        version="0.1.0",
        instructions=INSTRUCTIONS,
        middleware=[Guard(keys, schemas, posting, store.home_of)],
        extensions=[EventsExtension(events_listing, events_method_page)],
    )

    w = Writer(store, keys, feed.wake)

    # -- bot tools (action key) ---------------------------------------------

    @mcp.tool(
        description="List the bot messaging channels you are a member of, your home channel too.",
        annotations=READ_ONLY,
    )
    async def list_conversations(ctx: Context) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_MODEL)
        rows = store.channels_of(bot, "bot")
        only = only_conversation(request_headers(ctx))
        if only:
            # The Bot's own chat: its home channel alone, by its stored ``home_of``.
            rows = [r for r in rows if r["id"] == only and store.home_of(only) == bot]
        if posting.conversation is not None:
            rows = [r for r in rows if await posting.conversation(r["id"])]
        return {"conversations": rows}

    @mcp.tool(
        description="Read the latest messages of a channel you are in, newest first; with "
        "before, the ones older than that message id (to page back, or to reach a message "
        "a note names).",
        annotations=READ_ONLY,
    )
    async def read_history(
        ctx: Context, conversation: str, limit: int = 20, before: int = 0
    ) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_MODEL)
        if store.member_kind(conversation, bot) != "bot":
            raise ToolError(f"{bot} is not a member of {conversation}")
        if before < 0:
            raise ToolError("before must be a message id")
        rows = store.history(conversation, max(1, min(limit, HISTORY_MAX)), before or None)
        found = {"messages": rows}
        if gate is None:
            return found  # a test: no gate, nothing asked
        # Scrubbed as the delivered turn and the dashboard are: a person's post is
        # stored as written, so a pasted credential would reach the Bot here.
        out: list[Any] = []
        for batch in _batches(found["messages"]):
            scrubbed = await anyio.to_thread.run_sync(gate.scrub, {"messages": batch})
            if scrubbed is None or not isinstance(scrubbed.get("messages"), list):
                raise ToolError("could not check this channel's messages; try again")
            out.extend(scrubbed["messages"])
        return {"messages": out}

    @mcp.tool(description="Post a message in a channel you are a member of.")
    async def send_message(ctx: Context, conversation: str, text: str) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_MODEL)
        return w.post(conversation, bot, "bot", text)

    @mcp.tool(description="Edit a message you posted.")
    async def update_message(
        ctx: Context, conversation: str, message_id: str, text: str
    ) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_MODEL)
        mid = message_id_of(message_id)
        w.append(
            conversation,
            "message.updated",
            bot,
            {"message_id": mid, "text": checked_text(text)},
            w.message_check(conversation, bot, "bot", mid, True),
        )
        return {"ok": True}

    @mcp.tool(
        description="Add an emoji reaction to a message. emoji is the name without colons, e.g. 'eyes'."
    )
    async def add_reaction(
        ctx: Context, conversation: str, message_id: str, emoji: str
    ) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_MODEL)
        return w.react(conversation, bot, "bot", message_id, emoji, True)

    @mcp.tool(description="Remove an emoji reaction you added.")
    async def remove_reaction(
        ctx: Context, conversation: str, message_id: str, emoji: str
    ) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_MODEL)
        return w.react(conversation, bot, "bot", message_id, emoji, False)

    # -- harness (events key) -----------------------------------------------

    @mcp.tool(
        name="events_poll",
        meta={AUDIENCE: AUDIENCE_HARNESS},
        annotations=READ_ONLY,
        description="Kiro Crew's events shim only (SEP-3415 events/poll shape): new events "
        "after cursor. name: message.posted, reaction.added, member.changed, "
        "'*' for all, or message.received (all, under that one name).",
    )
    async def events_poll(
        ctx: Context, name: str = "message.received", cursor: str = "0", timeoutMs: int = 30_000
    ) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_HARNESS)
        return await events_page(bot, name, cursor, timeoutMs)

    @mcp.tool(
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew only: whether this bot may use the channel now.",
    )
    async def set_posting(ctx: Context, allowed: bool) -> dict[str, Any]:
        bot = w.caller(ctx, AUDIENCE_HARNESS)
        if allowed:
            posting.allowed.add(bot)
        else:
            posting.allowed.discard(bot)
        return {"ok": True}

    ui_tools.register(mcp, w)

    # Pinned SDK: the tool manager holds each registered tool's own argument schema.
    for tool in mcp._tool_manager.list_tools():
        audience = str((tool.meta or {}).get(AUDIENCE) or AUDIENCE_MODEL)
        schemas[tool.name] = (audience, frozenset((tool.parameters or {}).get("properties", {})))
    return mcp
