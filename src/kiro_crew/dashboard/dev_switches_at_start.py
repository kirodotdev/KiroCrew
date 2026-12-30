"""The Developer page's start-only config switches as this gateway started with them.

Settings > Developer > Feature previews shows a "Restart required" badge on a
switch whose saved value differs from the one the running gateway read at start.
Each key here is ``restart=True``: :func:`record` runs on the orchestrator's boot
config, :func:`record_broker` again on each broker start for the ``mcp_gateway``
keys the broker reads, and ``GET /api/status`` reports :func:`at_start`. A
restart re-runs the process, so the snapshot is always this gateway's own.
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
)


@dataclass
class _Snapshot:
    switches: dict[str, bool]
    wake_inbox: bool | None


_at_start: _Snapshot | None = None


def _read(cfg: Any, path: str) -> bool:
    node = cfg
    for part in path.split("."):
        node = getattr(node, part, None)
    return node is True


def record(cfg: Any) -> None:
    """Keep the switches and chat wake inbox availability from the gateway's boot config."""
    global _at_start
    _at_start = _Snapshot({path: _read(cfg, path) for path in DEV_SWITCH_KEYS}, _wake_inbox(cfg))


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


def record_broker(cfg: Any, *, prefix: str = "mcp_gateway.") -> None:
    """Update the switches the broker or remote-only subscription service just read."""
    if _at_start is None:
        return
    for path in DEV_SWITCH_KEYS:
        if path.startswith(prefix):
            _at_start.switches[path] = _read(cfg, path)


def wake_inbox_set() -> bool | None:
    """Whether this gateway started with a chat wake inbox, or ``None`` before boot."""
    return None if _at_start is None else _at_start.wake_inbox


def at_start() -> dict[str, bool] | None:
    """Each switch as this gateway started with it, or ``None`` before :func:`record`."""
    return None if _at_start is None else dict(_at_start.switches)
