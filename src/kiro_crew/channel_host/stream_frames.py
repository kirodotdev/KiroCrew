"""What an SEP-3415 ``events/stream`` message means, for every client Kiro Crew runs.

Two clients read push streams: the channel host's events shim (Streamable HTTP, one
SSE answer per stream, ``shim.EventsShim``) and the MCP gateway's event holder (stdio
through the gateway daemon, every stream's notifications on one connection, told apart
by ``_meta["io.modelcontextprotocol/subscriptionId"]``, ``mcp_gateway.event_holder``).
Each keeps its own transport; this module is what they share:

* :func:`read_frame`: which message it is (active, event, heartbeat, error, terminated,
  the stream's final answer), its cursor and its granted heartbeat;
* :func:`idle_bound_secs`: how long a stream may stay silent before it counts as dead
  (three heartbeats, as the spec says, from ``active`` on);
* :class:`StreamPosition`: when a cursor may be saved. An event's cursor is saved only
  after the event itself was stored. A cursor that carries no event (``active``, a
  heartbeat) is saved only while every event before it on this stream was stored: once
  one was not, nothing later on the stream is saved, and the client reopens from the
  cursor it saved last, so the event that was not stored comes again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

SUBSCRIPTION_ID = "io.modelcontextprotocol/subscriptionId"

ACTIVE = "active"
EVENT = "event"
HEARTBEAT = "heartbeat"
ERROR = "error"
TERMINATED = "terminated"
#: The stream's own JSON-RPC answer: an empty result (it ended) or an error.
END = "end"
OTHER = "other"

_METHODS = {
    "notifications/events/active": ACTIVE,
    "notifications/events/event": EVENT,
    "notifications/events/heartbeat": HEARTBEAT,
    "notifications/events/error": ERROR,
    "notifications/events/terminated": TERMINATED,
}
#: The fields of a pushed occurrence a client keeps (``_meta`` is the stream's own).
OCCURRENCE_FIELDS = ("eventId", "name", "timestamp", "data", "cursor")
#: Silent heartbeats after which a stream counts as dead.
IDLE_HEARTBEATS = 3
#: The longest cursor kept: a SEP-3415 cursor is opaque text of 1 to 4,096 characters.
CURSOR_MAX = 4096


def valid_cursor(value: object) -> bool:
    """A SEP-3415 cursor a client may keep: printable text of 1 to 4,096 characters."""
    return isinstance(value, str) and 0 < len(value) <= CURSOR_MAX and value.isprintable()


@dataclass(frozen=True)
class Frame:
    kind: str
    #: The position after this frame, or None (absent, null, or not one to keep).
    cursor: Optional[str] = None
    #: The occurrence, for an :data:`EVENT`.
    event: Optional[dict[str, Any]] = None
    #: ``active`` only: delivery starts later than the cursor sent.
    truncated: bool = False
    #: ``active`` only: the heartbeat the server granted, in ms.
    heartbeat_ms: Optional[int] = None
    #: :data:`ERROR`, :data:`TERMINATED`, or an :data:`END` that failed.
    error: Optional[dict[str, Any]] = None
    #: The ``subscriptionId`` the frame carries, as sent.
    subscription: Any = None


def read_frame(message: object) -> Frame:
    """The meaning of one message read off an ``events/stream``."""
    if not isinstance(message, dict):
        return Frame(OTHER)
    method = message.get("method")
    if method is None and "id" in message:
        error = message.get("error")
        return Frame(END, error=error if isinstance(error, dict) else None)
    kind = _METHODS.get(method) if isinstance(method, str) else None
    if kind is None:
        return Frame(OTHER)
    body = message.get("params")
    body = body if isinstance(body, dict) else {}
    meta = body.get("_meta")
    sub = meta.get(SUBSCRIPTION_ID) if isinstance(meta, dict) else None
    cursor = body.get("cursor") if valid_cursor(body.get("cursor")) else None
    if kind == EVENT:
        event = {k: body.get(k) for k in OCCURRENCE_FIELDS}
        return Frame(EVENT, cursor=cursor, event=event, subscription=sub)
    if kind in (ERROR, TERMINATED):
        error = body.get("error")
        return Frame(kind, error=error if isinstance(error, dict) else {}, subscription=sub)
    granted = body.get("heartbeatMs")
    beat = granted if isinstance(granted, int) and not isinstance(granted, bool) else None
    return Frame(
        kind,
        cursor=cursor,
        truncated=kind == ACTIVE and body.get("truncated") is True,
        heartbeat_ms=beat if beat is not None and beat > 0 else None,
        subscription=sub,
    )


def idle_bound_secs(heartbeat_ms: int) -> float:
    """How long a stream with *heartbeat_ms* may send nothing before it counts as dead."""
    return IDLE_HEARTBEATS * heartbeat_ms / 1000


class StreamPosition:
    """The cursor-save rule of one open stream (see the module text)."""

    def __init__(self) -> None:
        self.refused = False

    def may_save(self, frame: Frame) -> bool:
        """Whether *frame*'s cursor may be saved once its event (if any) was stored."""
        return not self.refused and frame.cursor is not None

    def not_stored(self) -> None:
        """An event on this stream was not stored: nothing later on it is saved."""
        self.refused = True
