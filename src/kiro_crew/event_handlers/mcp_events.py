"""The ``mcp_events`` source: an event the auto events shim took off a kit server.

The shim (``channel_host/auto_boot.py``) runs its own gates first: the event's
shape and ``eventId``, the chat's binding, and the per-event ``mcp`` ceiling. What
passes is wrapped in :func:`mcp_event` and has one receiver, ``session_wake``:
the chat's session is woken with the event's text. The wake callable is injected
by the shim, so this module knows no session or channel type.

A refusal (or no route) is the shim's own "not taken": the event is held and the
cursor stays before it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.event_core.adapters import CallableHandler
from kiro_crew.event_core.envelope import Event, event
from kiro_crew.event_core.registry import Binding, BindingRegistry

SOURCE = "mcp_events"
KIND_EVENT = "event"

BINDING_SESSION_WAKE = "session_wake"

#: The payload key that carries the server's event record.
EVENT = "event"

Run = Callable[[Any], Awaitable[Any]]


def mcp_event(record: dict[str, Any], server: str = "") -> Event:
    """The envelope of one record from *server* the shim is about to deliver.

    ``id`` is the server's own ``eventId``; ``resource_id`` is *server*.
    """
    return event(
        SOURCE, KIND_EVENT, str(record.get("eventId") or "-"), {EVENT: record}, resource_id=server
    )


def mcp_events_registry(*, wake: Run) -> BindingRegistry:
    """The source's one binding over the shim's own *wake* (record -> bool)."""
    registry = BindingRegistry(SOURCE)
    registry.register(
        Binding(
            BINDING_SESSION_WAKE,
            lambda _evt: True,
            CallableHandler(BINDING_SESSION_WAKE, wake, arg=EVENT, false_refuses=True),
        )
    )
    return registry


def build_for_conformance(make_run: Callable[[str], Run]) -> tuple[BindingRegistry, list[Event]]:
    """This source's registry over *make_run*'s handlers, and one event per binding."""
    registry = mcp_events_registry(wake=make_run(BINDING_SESSION_WAKE))
    return registry, [mcp_event({"eventId": "ev-1", "name": "e", "data": {}}, "server-1")]
