"""The ``webhooks`` source: one accepted ``POST /api/hooks/agent`` call.

The route (``dashboard/handlers/hooks.py``) runs every gate first, in the request
task: the kill switch, the auth throttle, the bearer, the source entry, the body
read, the signature, body validation, the destination agent, the one-turn-per-key
claim, capacity, the execution identity and the capacity permit. What is left is
wrapped in :func:`hook_event` and resolved over two bindings, in order:

1. ``register_hook``: the call's ``hook:`` id is a registered ``hooks.json`` row
   (the callback of a session that called ``register_hook``);
2. ``hook_agent``: any other call.

Both run the route's own turn runner, injected; the split records which kind of
callback ran. A registered callback runs in the ``register_hook`` part's mode, any
other in ``webhooks``' (:func:`part_of`).

The turn runs in a task of its own, so the route asks :func:`refusal` in the
request task before it creates that task: a refusal there releases the claim and
the permit in the code that owns them, and still answers the caller.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from kiro_crew.event_core.adapters import CallableHandler
from kiro_crew.event_core.envelope import Event, event
from kiro_crew.event_core.registry import Binding, BindingRegistry
from kiro_crew.event_core.router import NO_ROUTE

SOURCE = "webhooks"
KIND_CALLBACK = "callback"

#: The ``routing.core`` part of a registered hook's callback.
PART_REGISTER_HOOK = "register_hook"

BINDING_REGISTER_HOOK = "register_hook"
BINDING_HOOK_AGENT = "hook_agent"

#: The payload keys: the call (what the runner is handed) and whether it is registered.
CALL = "call"
REGISTERED = "registered"

Run = Callable[[Any], Awaitable[Any]]


#: Headers a sender names its delivery with, first match wins (GitHub's, then the
#: common generic ones).
DELIVERY_HEADERS = ("X-GitHub-Delivery", "X-Delivery-Id", "Idempotency-Key")

#: What a sender's delivery id may be: it is untrusted text that lands in an
#: attempt record and a log line, so it is held to a short, plain shape.
_DELIVERY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def delivery_id(headers: Mapping[str, str]) -> str:
    """The delivery id the sender gave in *headers*, or ``""`` when none is usable."""
    for name in DELIVERY_HEADERS:
        value = str(headers.get(name) or "").strip()
        if value and _DELIVERY_ID.fullmatch(value):
            return value
    return ""


def hook_event(session_key: str, registered: bool, call: Any, delivery: str = "") -> Event:
    """The envelope of one accepted call for *session_key*; *call* is the runner's input.

    ``resource_id`` is the hook session key. ``id`` names this one delivery: the
    sender's own *delivery* id (:func:`delivery_id`) when it gave one, else an id
    minted per accepted call, so two calls on the same session never share it.
    """
    return event(
        SOURCE,
        KIND_CALLBACK,
        f"{session_key}#{delivery or uuid.uuid4().hex}",
        {CALL: call, REGISTERED: bool(registered)},
        resource_id=session_key,
    )


def part_of(registered: bool) -> str:
    """The ``routing.core`` part a callback runs under."""
    return PART_REGISTER_HOOK if registered else SOURCE


def taken_by(registered: bool) -> str:
    """The binding the route's own path stands for, for the shadow."""
    return BINDING_REGISTER_HOOK if registered else BINDING_HOOK_AGENT


def webhooks_registry(*, run: Run) -> BindingRegistry:
    """The source's bindings, both over the route's turn runner *run* (call -> result)."""
    registry = BindingRegistry(SOURCE)
    registry.register(
        Binding(
            BINDING_REGISTER_HOOK,
            lambda evt: bool(evt.payload[REGISTERED]),
            CallableHandler(BINDING_REGISTER_HOOK, run, arg=CALL),
        )
    )
    registry.register(
        Binding(
            BINDING_HOOK_AGENT,
            lambda _evt: True,
            CallableHandler(BINDING_HOOK_AGENT, run, arg=CALL),
        )
    )
    return registry


def refusal(registry: BindingRegistry, evt: Event) -> str:
    """What the router would refuse *evt* with before its handler runs: ``""`` to
    admit, :data:`~kiro_crew.event_core.router.NO_ROUTE` when nothing matches.
    Runs no handler; may raise what a predicate raises."""
    return NO_ROUTE if registry.resolve(evt) is None else ""


def build_for_conformance(make_run: Callable[[str], Run]) -> tuple[BindingRegistry, list[Event]]:
    """This source's registry over *make_run*'s handlers, and one event per binding."""
    runs = {name: make_run(name) for name in (BINDING_REGISTER_HOOK, BINDING_HOOK_AGENT)}

    async def run(call: Any) -> Any:
        return await runs[call["binding"]](call)

    registry = webhooks_registry(run=run)
    events = [
        hook_event("hook:a", True, {"binding": BINDING_REGISTER_HOOK}),
        hook_event("hook:b", False, {"binding": BINDING_HOOK_AGENT}),
    ]
    return registry, events
