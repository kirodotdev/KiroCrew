"""The ``channel_host`` source: an event a channel server's shim polled for one bot.

The host's shim ``take`` (``channel_host/host.py``) answers ``server.ready`` first
and the events shim checked the event's shape, its MAC and its live marks before
that. What is left is wrapped in :func:`channel_event` and resolved over the
branches the shim always had, in their order:

1. ``stop``: a person pressed Stop (only while the host has a Stop handler);
2. ``member``: who joined or left, on a routed server (acked, no session);
3. ``routed``: any other event of a routed server (Bot messaging);
4. ``direct``: everything else, delivered to the bot's one session.

Handlers answer ``True``, ``False`` (held) or the shim's ``DROPPED`` string; the
router passes that through. A refusal or no route is ``False``, never
``DROPPED``, which would ack the event.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.event_core.adapters import CallableHandler
from kiro_crew.event_core.envelope import Event, event
from kiro_crew.event_core.registry import Binding, BindingRegistry

SOURCE = "channel_host"
KIND_MESSAGE = "message"
KIND_STOP = "stop"
KIND_MEMBER = "member"

BINDING_STOP = "stop"
BINDING_MEMBER = "member"
BINDING_ROUTED = "routed"
BINDING_DIRECT = "direct"

#: The payload key that carries the server's event record.
EVENT = "event"

Run = Callable[[Any], Awaitable[Any]]
Predicate = Callable[[Any], bool]


def channel_event(record: dict[str, Any], session_key: str = "") -> Event:
    """The envelope of one event record the shim for *session_key* hands its ``take``.

    ``id`` is the server's own ``eventId``; ``resource_id`` is *session_key*.
    """
    data = record.get("data")
    kind = data.get("kind") if isinstance(data, dict) else None
    kind = kind if kind in (KIND_STOP, KIND_MEMBER) else KIND_MESSAGE
    return event(
        SOURCE, kind, str(record.get("eventId") or "-"), {EVENT: record}, resource_id=session_key
    )


def channel_host_registry(
    *,
    is_stop: Predicate,
    is_member: Predicate,
    is_routed: Predicate,
    stop: Run,
    member: Run,
    routed: Run,
    direct: Run,
) -> BindingRegistry:
    """The source's bindings over the host's own branches and predicates.

    Each predicate reads the event record and is asked per event, in binding
    order: the host injects ``is_stop`` (a Stop while it has a Stop handler),
    ``is_member`` and ``is_routed`` (only for a server routed per session).
    """

    def on_record(predicate: Predicate) -> Callable[[Event], bool]:
        return lambda evt: bool(predicate(evt.payload[EVENT]))

    registry = BindingRegistry(SOURCE)
    for name, predicate, run in (
        (BINDING_STOP, is_stop, stop),
        (BINDING_MEMBER, is_member, member),
        (BINDING_ROUTED, is_routed, routed),
    ):
        registry.register(
            Binding(
                name,
                on_record(predicate),
                CallableHandler(name, run, arg=EVENT, false_refuses=True),
            )
        )
    registry.register(
        Binding(
            BINDING_DIRECT,
            lambda _evt: True,
            CallableHandler(BINDING_DIRECT, direct, arg=EVENT, false_refuses=True),
        )
    )
    return registry


def build_for_conformance(make_run: Callable[[str], Run]) -> tuple[BindingRegistry, list[Event]]:
    """This source's registry over *make_run*'s handlers, and one event per binding."""

    def kind_is(kind: str) -> Predicate:
        return lambda record: (record.get("data") or {}).get("kind") == kind

    registry = channel_host_registry(
        is_stop=kind_is(KIND_STOP),
        is_member=kind_is(KIND_MEMBER),
        is_routed=lambda record: bool(record.get("routed")),
        stop=make_run(BINDING_STOP),
        member=make_run(BINDING_MEMBER),
        routed=make_run(BINDING_ROUTED),
        direct=make_run(BINDING_DIRECT),
    )

    def record(n: int, kind: str = "", routed: bool = False) -> dict[str, Any]:
        data = {"kind": kind} if kind else {}
        return {"eventId": f"chat:bot:{n}", "cursor": str(n), "data": data, "routed": routed}

    events = [
        channel_event(record(1, KIND_STOP), "session:conformance"),
        channel_event(record(2, KIND_MEMBER), "session:conformance"),
        channel_event(record(3, routed=True), "session:conformance"),
        channel_event(record(4), "session:conformance"),
    ]
    return registry, events
