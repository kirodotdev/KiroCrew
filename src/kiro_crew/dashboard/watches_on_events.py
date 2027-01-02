"""Dashboard pull request watches on the Event service, behind a Developer switch.

``channel_servers.watches_on_events`` is off by default and read when the gateway starts
(:func:`record`, beside ``dev_switches_at_start.record``). Off, nothing changes: every
watch arms and runs on today's engine, and ``deliver: "events"`` stays the opt-in it is.
On, with every start fact below true, a dashboard chat's ``monitor_watch`` on one GitHub
pull request with no ``also_wake_on``, and its ``monitor_start`` naming one github.com
pull request, arm on the Event service without ``deliver``
(``session_directive_apply_monitor``). Such a row says so in its state
(:data:`UNDER_SWITCH`).

The start facts are read once, from the config the gateway started with, never from a
timeout: the switch, MCP event subscriptions on, a chat wake inbox that carries events, a
stub server (so the broker and the Event source start), and ``kirocrew-watch`` offered and
not taken by a server of the user's. A slow broker is none of them. When one is false at
start, or the switch is off, every row armed under the switch goes back to today's engine
(:func:`way_back_due`, ``autonudge_service.event_way_back``), and until it has gone the
Event source does not resume it (:func:`held_back`), so no row polls or sends first.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

from kiro_crew.events.api import HEALTHS_ENDED, WATCH_SERVER

logger = logging.getLogger(__name__)

SWITCH = "channel_servers.watches_on_events"
#: The key of a watch row's state that says it was armed under :data:`SWITCH`. The way
#: back touches only such rows; an opt-in ``deliver: "events"`` row has none.
UNDER_SWITCH = "under_switch"
#: The key that says the turn that armed the row followed the chat's mode
#: (``wake_rights.setter_follows`` is True), so its wake may too (``mcp_event_sink``).
CHAT_MODE = "chat_mode"


@dataclass(frozen=True)
class _Facts:
    switch: bool
    #: The start config's facts: MCP events' inbox and a stub server.
    events_path: bool
    #: Whether ``kirocrew-watch`` is offered, read off the event loop once after start
    #: (:func:`read_offer`); None until then.
    offer: bool | None = True


_facts: _Facts | None = None
#: The boot config's ``mcp_gateway`` section, kept for :func:`read_offer`'s one read.
_gateway: Any = None


def _events_path(cfg: Any, *, no_crons: bool) -> bool:
    """Whether this gateway's start config runs the Event path a watch needs: a stub server
    (no broker, so no Event source, without one) and a chat wake inbox that carries
    events. Reads only the config object."""
    from kiro_crew.scheduling.default_store import events_inbox

    gateway = getattr(cfg, "mcp_gateway", None)
    if not tuple(getattr(gateway, "stub_servers", None) or ()):
        return False
    return events_inbox(getattr(cfg.channel_servers, "wakes", {}), no_crons=no_crons) is not None


def _offered(gateway: Any) -> bool:
    """Whether the gateway offers ``kirocrew-watch`` and no server of the user's takes its
    name. Blocking: it reads the user's agent specs and ``mcp.json``."""
    from kiro_crew.mcp_gateway.owned_targets import names_to_offer

    stubs = tuple(getattr(gateway, "stub_servers", None) or ())
    return WATCH_SERVER in names_to_offer(gateway, stubs)


def record(cfg: Any, *, no_crons: bool = False) -> None:
    """Keep the start facts from the gateway's boot config, reading only that config: the
    offer, which reads files, is read later off the event loop (:func:`read_offer`)."""
    from kiro_crew.dashboard.dev_switches_at_start import started_on

    global _facts, _gateway
    # A new start: its own way back has not run yet, whatever an earlier start ran.
    _ran.clear()
    on = started_on(SWITCH)
    path = False
    if on:
        try:
            path = _events_path(cfg, no_crons=no_crons)
        except Exception:  # noqa: BLE001 - unreadable is "not there": today's engine runs
            logger.warning("watches on events: the start config could not be read", exc_info=True)
    _gateway = getattr(cfg, "mcp_gateway", None) if on and path else None
    _facts = _Facts(switch=on, events_path=path, offer=None if on and path else False)
    if on and not path:
        logger.info(
            "watches on events: the switch is on, but MCP events' wake inbox or a stub "
            "server is not set up; watches run on today's engine"
        )


async def read_offer() -> None:
    """Read the last start fact, the offer of ``kirocrew-watch``, once, off the event loop,
    from the boot config :func:`record` kept. The way back and the Event source's start
    await it before they ask :func:`way_back_due` or :func:`held_back`."""
    global _facts
    facts = _facts
    if facts is None or facts.offer is not None:
        return
    import asyncio

    try:
        offer = await asyncio.to_thread(_offered, _gateway)
    except Exception:  # noqa: BLE001 - unreadable is "not there": today's engine runs
        logger.warning("watches on events: the offer could not be read", exc_info=True)
        offer = False
    if _facts is facts:
        _facts = _Facts(switch=facts.switch, events_path=facts.events_path, offer=offer)
        if not offer:
            logger.info(
                "watches on events: %s is not offered; watches run on today's engine",
                WATCH_SERVER,
            )


def routes() -> bool:
    """Whether a new eligible arm goes to the Event service: the switch and every start
    fact, the offer read. False outside a gateway (no :func:`record`)."""
    return _facts is not None and _facts.switch and _facts.events_path and _facts.offer is True


def way_back_due() -> bool:
    """Whether the rows armed under the switch go back to today's engine at this start:
    the switch is off, or a start fact is false. False before :func:`record` and while the
    offer is not read yet, so nothing moves on a guess."""
    if _facts is None or _facts.offer is None:
        return False
    return not (_facts.switch and _facts.events_path and _facts.offer)


def under_switch(state: Mapping[str, Any] | None) -> bool:
    """Whether a watch row's *state* says it was armed under the switch."""
    return isinstance(state, Mapping) and state.get(UNDER_SWITCH) is True


def held_back(row: Mapping[str, Any]) -> bool:
    """Whether the Event source must not resume *row* at start: armed under the switch and
    still live while its way back is due, or one a cut-off way back left ``moving_back`` or
    ``moved_back``.
    It stays as it is, polling and sending nothing, until ``event_way_back`` moves it (the
    source is handed this check as ``McpSource(held_back=...)``). A row that ended on its
    own drains its outbox, so its last notice still reaches the chat."""
    from kiro_crew.autonudge_service.event_way_back import MOVED_BACK, MOVING_BACK

    if not under_switch(row.get("state")):
        return False
    if row.get("reason") in (MOVING_BACK, MOVED_BACK):
        return True  # Its wake goes, or went, with its loop: never drained here.
    return way_back_due() and row.get("health") not in HEALTHS_ENDED


#: Set once this process's way back ran (``event_way_back.before_arm``), moved or not: the
#: Event source's start waits on it (:func:`way_back_done`), so no row is resumed while it
#: moves. Per process.
_ran: dict[str, Any] = {}


def _ran_event() -> Any:
    import asyncio

    event = _ran.get("event")
    if event is None:
        event = _ran["event"] = asyncio.Event()
    return event


def way_back_hook(home: Any, orch: Any) -> Any:
    """The auto-nudge service's ``before_arm`` hook for gateway *orch* on data home *home*:
    it moves the due watch rows back into the service (``event_way_back.before_arm``)."""
    from kiro_crew.autonudge_service import event_way_back

    return lambda svc: event_way_back.before_arm(svc, home, orch)


def way_back_ran() -> None:
    """The way back ran (or will not run here): the Event source may start."""
    _ran["done"] = True
    _ran_event().set()


async def way_back_done(home: Any) -> None:
    """Wait until the way back ran, when the Event store of *home* holds a row it may move
    (armed under the switch, live, ``moving_back`` or ``moved_back``): a store with none starts at once, as
    before the switch existed. A gateway whose auto-nudge service does not start calls
    :func:`way_back_ran` itself. Awaited only in the source's own start task, never on the
    gateway's start path."""
    if _facts is None or _ran.get("done"):
        return
    import asyncio

    from kiro_crew.autonudge_service import event_way_back

    def pending() -> bool:
        events = event_way_back._open(home)
        return events is not None and bool(event_way_back._due_rows(events, due=True))

    if await asyncio.to_thread(pending):
        await _ran_event().wait()
