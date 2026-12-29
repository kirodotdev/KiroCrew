"""Who is calling, what they may list, and what they may pass.

The Slack server's guard (``kirocrew_channel_kit.guard``) with one more caller
kind. Three keys, told apart by the bearer key on each HTTP request:

* a bot's action key: the model tools (send, read, react, list);
* a bot's events key: the SEP-3415 ``events/*`` methods and ``set_posting``,
  held by Kiro Crew's channel host, never by the model;
* a UI key: the Crew API's own routes (make a channel, add or remove a member,
  post or react as a person, read a channel's status);
* anything else: nothing.

:class:`Guard` is SDK middleware, so it runs before the SDK looks a tool up. It
filters ``tools/list`` per caller, so a caller never sees a tool it cannot call,
and it refuses a ``tools/call`` whose arguments name a property the tool does not
declare (the SDK drops unknown arguments silently). A bot's model tools are refused
until the host said that bot may post (:class:`Posting`). A request that names
:data:`ONLY_HEADER` (the facade a Bot's own chat holds) may use that conversation
alone, and only while its stored ``home_of`` is the calling bot.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerMiddleware, ServerRequestContext
from mcp_types import CallToolResult, ListToolsResult, TextContent

from kirocrew_channel_kit.events import gate as events_gate

#: ``_meta`` key that marks which caller kind a tool is for.
AUDIENCE = "io.kirocrew/audience"
AUDIENCE_MODEL = "model"
AUDIENCE_HARNESS = "harness"
AUDIENCE_UI = "ui"


class Keys:
    """Bearer key -> (who, audience). For a UI key, *who* is a label only."""

    def __init__(
        self,
        action: Mapping[str, str],
        events: Mapping[str, str],
        ui: Mapping[str, str] | None = None,
    ):
        self._by_key: dict[str, tuple[str, str]] = {}
        for key, bot in action.items():
            self._by_key[key] = (bot, AUDIENCE_MODEL)
        for key, bot in events.items():
            self._by_key[key] = (bot, AUDIENCE_HARNESS)
        for key, label in (ui or {}).items():
            self._by_key[key] = (label, AUDIENCE_UI)

    def lookup(self, headers: Mapping[str, str] | None) -> tuple[str, str] | None:
        raw = ""
        if headers is not None:
            raw = headers.get("authorization") or headers.get("Authorization") or ""
        key = raw.removeprefix("Bearer ").strip()
        return self._by_key.get(key) if key else None


#: Set by Kiro Crew's scoped facade (``kiro_crew.channel_host.facade_bridge``).
ONLY_HEADER = "x-bot-messaging-only"


def only_conversation(headers: Mapping[str, str] | None) -> str:
    """The one conversation a scoped facade's request may use, or ``""``."""
    if headers is None:
        return ""
    return str(headers.get(ONLY_HEADER) or headers.get("X-Bot-Messaging-Only") or "")


def request_headers(ctx: Any) -> Mapping[str, str] | None:
    """The HTTP headers of the request behind *ctx*, or None (stdio)."""
    request = getattr(ctx, "request", None)
    headers = getattr(request, "headers", None)
    return headers if headers is not None else getattr(ctx, "headers", None)


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def _tool_audience(tool: Any) -> str:
    meta = getattr(tool, "meta", None) or {}
    return str(meta.get(AUDIENCE) or AUDIENCE_MODEL)


class Posting:
    """Which bots Kiro Crew's policy lets use the chat now.

    Enforced here, at the server's own dispatch, because a bot that reads its action
    key can call this server without Kiro Crew's facade. A bot posts only once the
    host said so (``set_posting``, harness only). For the built-in server the host
    asks only that the bot has a chat session; for a ``channel_servers`` entry
    running this package it asks the bot's ``capabilities.messaging`` grant and
    ``channels`` member, so a host that cannot ask leaves it unable to post.

    *conversation*, when set, asks the policy's posture whether this chat may use
    a conversation; every model tool call that names one is asked, and
    ``list_conversations`` shows only the ones it allows.
    """

    def __init__(self, conversation: Callable[[str], Awaitable[bool]] | None = None) -> None:
        self.allowed: set[str] = set()
        self.conversation = conversation


class Guard(ServerMiddleware[Any]):
    def __init__(
        self,
        keys: Keys,
        schemas: dict[str, tuple[str, frozenset[str]]],
        posting: Posting | None = None,
        home_of: Callable[[str], str] | None = None,
    ):
        """*schemas*: tool name -> (audience, declared argument names). *home_of*:
        the Bot whose home a channel is by its stored ``home_of``, or ``""``."""
        self.keys = keys
        self.schemas = schemas
        self.posting = posting
        self.home_of = home_of

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        who = self.keys.lookup(request_headers(ctx))
        # The Events extension: a bot's events key only (``kirocrew_channel_kit.events``).
        answer = events_gate(ctx, call_next, who is not None and who[1] == AUDIENCE_HARNESS)
        if answer is not None:
            return await answer
        if ctx.method not in ("tools/list", "tools/call"):
            return await call_next(ctx)
        if ctx.method == "tools/list":
            result = await call_next(ctx)
            audience = who[1] if who else None
            if isinstance(result, ListToolsResult):
                kept = [t for t in result.tools if _tool_audience(t) == audience]
                return result.model_copy(update={"tools": kept})
            if isinstance(result, dict):
                tools = [
                    t
                    for t in result.get("tools", [])
                    if (t.get("_meta") or {}).get(AUDIENCE, AUDIENCE_MODEL) == audience
                ]
                return {**result, "tools": tools}
            return result
        params = ctx.params or {}
        name = str(params.get("name", ""))
        schema = self.schemas.get(name)
        if who is None:
            return _error("this caller is not allowed to use this channel")
        if schema is None or schema[0] != who[1]:
            return _error(f"no tool {name!r} on this channel")
        args = params.get("arguments") or {}
        unknown = sorted(set(args) - schema[1]) if isinstance(args, dict) else []
        if unknown:
            return _error(
                f"{name} does not take {', '.join(unknown)}; it takes {', '.join(sorted(schema[1])) or 'no arguments'}"
            )
        only = only_conversation(request_headers(ctx))
        if only and who[1] == AUDIENCE_MODEL and "conversation" in schema[1]:
            named = args.get("conversation") if isinstance(args, dict) else None
            if named != only or self.home_of is None or self.home_of(only) != who[0]:
                return _error(f"this chat may only use {who[0]}'s home channel {only}")
        elif only and who[1] == AUDIENCE_MODEL and name != "list_conversations":
            return _error(f"this chat may only use {who[0]}'s home channel {only}")
        if self.posting is not None and who[1] == AUDIENCE_MODEL:
            if who[0] not in self.posting.allowed:
                return _error("Kiro Crew's policy does not let this bot use this channel now")
            conversation = args.get("conversation") if isinstance(args, dict) else None
            if self.posting.conversation is not None and conversation is not None:
                if not await self.posting.conversation(str(conversation)):
                    return _error(f"Kiro Crew's policy does not let this chat use {conversation}")
        return await call_next(ctx)
