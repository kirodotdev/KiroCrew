"""The Developer page's start-only config switches as this gateway started with them.

Settings > Developer > Feature previews shows a "Restart required" tag on a
switch whose saved value differs from the one the running gateway started with.
:func:`record` runs on the orchestrator's boot config, and ``GET /api/status``
reports :func:`at_start`. Only a switch that waits for a gateway restart
(``config.schema.requires_restart``: ``channel_servers.webhook_inbox``,
``channel_servers.loops_on_schedule``, ``channel_servers.slack_listen_rules``,
``channel_servers.wake_policy_at_claim``,
``channel_servers.webhook_wake_inbox``, ``channel_servers.missed_minute_at_start``,
``channel_servers.patrol_wake_outbox`` and ``channel_servers.watches_on_events``) is
reported;
the three ``mcp_gateway`` switches apply on the running gateway, so the page has
nothing to compare them with and tags none of them. A restart re-runs the process,
so the snapshot is always this gateway's own. A switch read only at start reads it
here too (:func:`started_on`), so its tag and its effect agree.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The config paths the page's switches write, in the order the page shows them.
DEV_SWITCH_KEYS: tuple[str, ...] = (
    "mcp_gateway.event_subscriptions.enabled",
    "mcp_gateway.resource_subscriptions.enabled",
    "mcp_gateway.resource_subscriptions.event_service",
    "channel_servers.webhook_inbox",
    "channel_servers.loops_on_schedule",
    "channel_servers.slack_listen_rules",
    "channel_servers.wake_policy_at_claim",
    "channel_servers.webhook_wake_inbox",
    "channel_servers.missed_minute_at_start",
    "channel_servers.patrol_wake_outbox",
    "channel_servers.watches_on_events",
)


@dataclass
class _Snapshot:
    switches: dict[str, bool]
    wake_inbox: bool | None
    #: Whether a chat inbox on this computer starts: what webhook messages through it need.
    local_wake_inbox: bool | None = None
    #: When the gateway's boot recorded this (``time.time``): where its start is measured from.
    at: float = 0.0


_at_start: _Snapshot | None = None


def _read(cfg: Any, path: str) -> bool:
    node = cfg
    for part in path.split("."):
        node = getattr(node, part, None)
    return node is True


def record(cfg: Any, *, no_crons: bool = False) -> None:
    """Keep the switches and chat wake inbox availability from the gateway's boot config
    (*no_crons*: started with ``--no-crons``, which holds back the local default inbox)."""
    import time

    global _at_start
    _at_start = _Snapshot(
        {path: _read(cfg, path) for path in DEV_SWITCH_KEYS},
        _wake_inbox(cfg),
        _local_wake_inbox(cfg, no_crons),
        time.time(),
    )


def _local_wake_inbox(cfg: Any, no_crons: bool) -> bool | None:
    """Whether *cfg* starts a chat inbox on this computer, as the start of
    ``channel_servers.webhook_wake_inbox`` tests it, or ``None`` when it cannot be read."""
    try:
        from kiro_crew.dashboard.webhook_wake_inbox_boot import local_inbox

        return local_inbox(cfg, no_crons=no_crons)
    except Exception:
        logger.debug("could not read channel_servers.wakes at start", exc_info=True)
        return None


def _wake_inbox(cfg: Any) -> bool | None:
    """Whether *cfg* gives the event switches a usable chat wake inbox, or ``None``.

    Runs on the boot path, so a value it cannot read reports nothing rather than
    stopping the gateway.
    """
    try:
        from kiro_crew.scheduling.default_store import events_inbox

        return events_inbox(cfg.channel_servers.wakes) is not None
    except Exception:
        logger.debug("could not read channel_servers.wakes at start", exc_info=True)
        return None


def local_wake_inbox_set() -> bool | None:
    """Whether this gateway started with a chat inbox on this computer, or ``None`` before
    boot: the only one ``channel_servers.webhook_wake_inbox`` works with."""
    return None if _at_start is None else _at_start.local_wake_inbox


def wake_inbox_set() -> bool | None:
    """Whether this gateway started with a chat wake inbox, or ``None`` before boot."""
    return None if _at_start is None else _at_start.wake_inbox


def at_start() -> dict[str, bool] | None:
    """Each switch that waits for a gateway restart, as this gateway started with it,
    or ``None`` before :func:`record`."""
    if _at_start is None:
        return None
    from kiro_crew.config.schema import requires_restart

    return {path: on for path, on in _at_start.switches.items() if requires_restart(path)}


def started_at() -> float | None:
    """When this gateway's boot recorded its switches, or None before :func:`record`."""
    return None if _at_start is None else _at_start.at


def started_on(path: str) -> bool:
    """Whether this gateway started with the switch *path* on: False before :func:`record`,
    so code that runs outside a gateway reads every switch as off, its default."""
    return _at_start is not None and _at_start.switches.get(path) is True
