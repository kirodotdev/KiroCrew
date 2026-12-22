"""SEP-3415 ``events/list`` and ``events/poll`` for a shipped channel server.

The Slack and bot messaging servers (``kirocrew_channel_slack``,
``kirocrew_channel_bot_messaging``) answer their ``events_poll`` tool; this
extension makes them also answer the real methods and advertise
``io.modelcontextprotocol/events`` in their capabilities, through the pinned SDK's
own extension seam (``mcp.server.extension.Extension``, SEP-2133). The server
passes its own two callables, so both doors run one implementation:

* ``listing(headers)``: the ``events/list`` entries for the caller;
* ``page(headers, name, cursor, arguments)``: one page, exactly what the tool
  answers for ``{name, cursor, **arguments}``.

Whatever either raises (a ``ToolError`` refusal, a bad cursor) reaches the caller
as a JSON-RPC error, as any failure of the tool reaches it as a tool error. The tool stays for third-party hosts and old clients.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, RequestParams

#: The extension's identifier (``capabilities.extensions``).
EVENTS_EXTENSION = "io.modelcontextprotocol/events"

Headers = Mapping[str, str] | None
Listing = Callable[[Headers], Awaitable[list[dict[str, Any]]]]
Page = Callable[[Headers, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]


class EventsListParams(RequestParams):
    pass


class EventsPollParams(RequestParams):
    name: str = ""
    arguments: dict[str, Any] | None = None
    cursor: str | None = None


def _headers(ctx: Any) -> Headers:
    """The HTTP headers of the request behind *ctx*, or None (stdio)."""
    request = getattr(ctx, "request", None)
    headers = getattr(request, "headers", None)
    return headers if headers is not None else getattr(ctx, "headers", None)


def _refusal(exc: Exception) -> MCPError:
    return MCPError(code=INVALID_PARAMS, message=str(exc)[:200] or type(exc).__name__)


class EventsExtension(Extension):
    """``events/list`` + ``events/poll`` over a server's own *listing* and *page*."""

    identifier = EVENTS_EXTENSION

    def __init__(self, listing: Listing, page: Page) -> None:
        self._listing = listing
        self._page = page

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding("events/list", EventsListParams, self._list),
            MethodBinding("events/poll", EventsPollParams, self._poll),
        )

    async def _list(self, ctx: Any, params: EventsListParams) -> dict[str, Any]:
        try:
            return {"events": await self._listing(_headers(ctx))}
        except MCPError:
            raise
        except Exception as exc:  # noqa: BLE001 - as the tool answers any failure: an error
            raise _refusal(exc) from None

    async def _poll(self, ctx: Any, params: EventsPollParams) -> dict[str, Any]:
        try:
            return await self._page(
                _headers(ctx), params.name, params.cursor or "0", dict(params.arguments or {})
            )
        except MCPError:
            raise
        except Exception as exc:  # noqa: BLE001 - as the tool answers any failure: an error
            raise _refusal(exc) from None
