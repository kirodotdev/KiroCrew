"""Who is calling, what they may list, and what they may pass.

The kinds of caller, told apart by the bearer key on each HTTP request:

* a bot's action key: the model tools only (send, read, react, search);
* a bot's events key: Kiro Crew's own tools and the Events extension
  (``events/*``, :mod:`kirocrew_channel_kit.events`), held by Kiro Crew's events
  shim, never by the model;
* a UI key (``CHANNEL_UI_KEYS``): the tools marked for Kiro Crew's own dashboard
  routes only, held by the channel host, never by a bot;
* anything else: nothing.

:class:`Guard` is SDK middleware, so it runs before the SDK looks a tool up. It
filters ``tools/list`` per caller, so a bot never sees a tool it cannot call
(the experiment found every key could list every tool), and it refuses a
``tools/call`` whose arguments name a property the tool does not declare (the
SDK drops unknown arguments silently, so a Telegram-style ``thread_id`` on a
tool without one used to post to the main chat).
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
    """Bearer key -> (bot, audience). For a UI key, *bot* is a label only."""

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
    """Which bots Kiro Crew's policy lets post now, and the text scrub for their calls.

    Enforced here, at the server's own dispatch, because a bot that reads its action
    key can call this server without Kiro Crew's facade. A bot posts only once the
    host said so (``set_posting``, gateway-only), so a host that cannot ask the
    policy leaves it unable to post.
    """

    def __init__(
        self,
        redact: Callable[[str], str] | None,
        conversation_ok: Callable[[str], Awaitable[bool]] | None = None,
    ):
        self.allowed: set[str] = set()
        self.redact = redact
        #: Whether the policy lets this channel use a conversation; None admits all.
        self.conversation_ok = conversation_ok

    async def may_write(self, bot: str, conversation: str) -> bool:
        """The grant and the conversation policy, asked again before a further write:
        the Guard asks them once, at dispatch, and a call may outlive a revocation."""
        if bot not in self.allowed:
            return False
        if self.conversation_ok is not None and not await self.conversation_ok(conversation):
            return False
        # Asked again: set_posting(False) may have landed during the await above.
        return bot in self.allowed

    def scrub(self, value: Any) -> Any:
        if self.redact is None:
            return value
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, list):
            return [self.scrub(v) for v in value]
        if isinstance(value, dict):
            return {k: self.scrub(v) for k, v in value.items()}
        return value


class Guard(ServerMiddleware[Any]):
    def __init__(
        self,
        keys: Keys,
        schemas: dict[str, tuple[str, frozenset[str]]],
        posting: Posting | None = None,
    ):
        """*schemas*: tool name -> (audience, declared argument names)."""
        self.keys = keys
        self.schemas = schemas
        self.posting = posting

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
        if self.posting is not None:
            if who[1] == AUDIENCE_MODEL and who[0] not in self.posting.allowed:
                return _error("Kiro Crew's policy does not let this bot use this channel now")
            # Every caller, Kiro Crew's own tools included: a conversation
            # the policy refuses gets nothing from this server.
            conversation = args.get("conversation") if isinstance(args, dict) else None
            if (
                self.posting.conversation_ok is not None
                and isinstance(conversation, str)
                and not await self.posting.conversation_ok(conversation)
            ):
                return _error(f"Kiro Crew's policy does not allow conversation {conversation!r}")
        if self.posting is not None and who[1] == AUDIENCE_MODEL:
            if isinstance(args, dict) and isinstance(params, dict):
                params["arguments"] = self.posting.scrub(args)
        return await call_next(ctx)
