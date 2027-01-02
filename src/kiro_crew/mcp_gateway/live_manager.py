"""The broker manager this process's gateway runs right now, or None.

The gateway orchestrator keeps its manager on itself, and the dashboard state keeps
a copy for the dashboard's routes. Code that holds neither (the KAS readiness
barrier, ``acp/mcp_spawn_gate_read.py``) reads it here. The broker publishes its
manager at the one point where a start succeeded and clears it at the one point
where it stops (``slack/gateway_runtime/mcp_broker.py``), so a stopped or
restarting broker reads as None, never as the old manager.

It also holds the boot's hold on background chat starts: the gateway boot takes it
before the dashboard can start a chat, and the boot's first MCP apply
(``_auto_share_mcp_servers``) releases it. Until then a resumed or pre-started chat
waits (:func:`wait_for_boot_apply`), because a chat that starts before the stubs
land runs its own copy of every routed server until it is reset.

Imports only the standard library: a process without a gateway reads None at no cost.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.manager import GatewayManager

logger = logging.getLogger(__name__)

_LIVE_MANAGER: Optional["GatewayManager"] = None

# How long after the hold is taken a background chat start waits for the boot's
# first MCP apply. A gateway restarted on a host at load 35-42, with about 20
# chats resuming, started gatewayd 121 s after the gateway itself, against
# about 4 s on a quiet heavy home; 180 s covers that case by half again. Past it
# the start goes on with its own servers, as every start did before the hold.
BOOT_APPLY_WAIT_SECS = 180.0

_BOOT_APPLY: Optional["asyncio.Event"] = None
_BOOT_APPLY_DEADLINE = 0.0


def set_live_manager(manager: Optional["GatewayManager"]) -> None:
    """Publish the manager whose start succeeded, or clear it on broker stop."""
    global _LIVE_MANAGER
    _LIVE_MANAGER = manager


def live_manager() -> Optional["GatewayManager"]:
    return _LIVE_MANAGER


async def broker_serving(manager: Any) -> bool:
    """Whether *manager* has a daemon: one it spawned, or an adopted one that answers.

    ``GatewayManager.is_running`` reads the spawned process only, so it is False
    for an adopted daemon. ``_adopted`` alone does not prove one is up (the
    watchdog sets it again after a failed respawn), so that daemon is pinged.
    """
    if manager is None:
        return False
    if manager.is_running:
        return True
    return getattr(manager, "_adopted", False) is True and bool(await manager.ping())


async def adopted_target_stems(manager: Any) -> Optional[frozenset[str]]:
    """The target stems an adopted daemon reports it serves; none when it does not say.

    ``None`` when no adopted daemon answers, so one ping settles both whether it is
    up and what it serves, and a timeout never reads as a missing target. The
    manager's own spec is what this gateway wanted, not what the daemon routes.
    """
    if getattr(manager, "_adopted", False) is not True:
        return None
    pong = await manager._ping_payload()
    if pong is None:
        return None
    targets = pong.get("targets")
    return (
        frozenset(t for t in targets if isinstance(t, str))
        if isinstance(targets, list)
        else frozenset()
    )


def hold_starts_until_boot_apply() -> None:
    """Take the hold: background chat starts wait until :func:`release_boot_apply_hold`."""
    global _BOOT_APPLY, _BOOT_APPLY_DEADLINE
    _BOOT_APPLY = asyncio.Event()
    _BOOT_APPLY_DEADLINE = time.monotonic() + BOOT_APPLY_WAIT_SECS


def release_boot_apply_hold() -> None:
    """Release the hold, whatever the apply did: a failed apply falls back at once."""
    if _BOOT_APPLY is not None:
        _BOOT_APPLY.set()


def boot_apply_pending() -> bool:
    """Whether a background chat start that begins now would wait on the hold."""
    return (
        _BOOT_APPLY is not None
        and not _BOOT_APPLY.is_set()
        and time.monotonic() < _BOOT_APPLY_DEADLINE
    )


async def wait_for_boot_apply(what: str) -> bool:
    """Wait for the boot's first MCP apply, at most until the hold's deadline.

    True when it landed (or no hold was taken), False when the deadline passed
    first. The first wait to pass it releases the hold and writes the one log
    line, naming *what* (a chat key or a label) as the start that found it.
    """
    event = _BOOT_APPLY
    if event is None or event.is_set():
        return True
    try:
        async with asyncio.timeout(max(0.0, _BOOT_APPLY_DEADLINE - time.monotonic())):
            await event.wait()
        return True
    except TimeoutError:
        if event.is_set():
            return False  # another wait passed the deadline first and released the hold
        event.set()
        logger.warning(
            "mcp-gateway: the boot's MCP apply did not land within %.0f s of the boot; "
            "background chat starts no longer wait for it (first to pass the deadline: %s)",
            BOOT_APPLY_WAIT_SECS,
            what,
        )
        return False
