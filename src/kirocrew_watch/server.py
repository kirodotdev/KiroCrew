"""The ``kirocrew-watch`` MCP server: :class:`~kirocrew_watch.watch.Watch` behind the
SEP-3415 Events extension.

It serves ``events/list`` and ``events/poll`` and advertises
``io.modelcontextprotocol/events`` in ``server/discover``. Only poll delivery is
offered: the server keeps no state between requests, so there is no stream or
webhook to hold. It has no tools.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParams
from pydantic import ConfigDict, Field

from kirocrew_watch.watch import Watch, WatchError

EVENTS_EXTENSION = "io.modelcontextprotocol/events"
SERVER_NAME = "kirocrew-watch"


class _ListParams(RequestParams):
    model_config = ConfigDict(extra="allow")
    cursor: str | None = None


class _PollParams(RequestParams):
    # Fields are read raw and checked by ``Watch``, so a wrong type gets the same
    # InvalidParams wording as a wrong value.
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    name: Any = None
    arguments: Any = None
    cursor: Any = None
    max_events: Any = Field(default=None, alias="maxEvents")
    max_age_ms: Any = Field(default=None, alias="maxAgeMs")


def _rpc_error(error: WatchError) -> MCPError:
    return MCPError(error.code, error.message, error.data)


class WatchEvents(Extension):
    """The Events extension's two request methods, served by one :class:`Watch`."""

    identifier = EVENTS_EXTENSION

    def __init__(self, watch: Watch) -> None:
        self._watch = watch

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding("events/list", _ListParams, self._list),
            MethodBinding("events/poll", _PollParams, self._poll),
        )

    async def _list(self, ctx: Any, params: _ListParams) -> dict[str, Any]:
        # One page holds every event type, so a pagination cursor has nothing to
        # page to and is ignored.
        return self._watch.list_events()

    async def _poll(self, ctx: Any, params: _PollParams) -> dict[str, Any]:
        # ``maxAgeMs`` bounds a replay, and there is none: a cursor names only the
        # last value seen, and the next read reports the state now.
        try:
            return await self._watch.poll(
                params.name, params.arguments, params.cursor, params.max_events
            )
        except WatchError as exc:
            raise _rpc_error(exc) from None


def create_server(watch: Watch) -> MCPServer[Any]:
    return MCPServer(
        SERVER_NAME,
        version="0.1.0",
        instructions="Pull requests and GitHub Actions runs as MCP events (events/list, "
        "events/poll). It has no tools.",
        extensions=[WatchEvents(watch)],
    )
