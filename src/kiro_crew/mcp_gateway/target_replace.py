"""Swap the launch of servers a running gateway daemon already routes.

The client half of the daemon's ``replace-targets`` control frame
(``daemon.control._apply_replace_targets``). The gateway sends it when only the
launch of routed servers moved, instead of stopping the daemon and resetting every
open chat. The manager's spec is updated too, so a watchdog respawn bakes the new
map into the next daemon's environment.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING, Collection, Mapping

from kiro_crew.mcp_gateway.launch_approval import target_env_stem, target_stem

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.manager import GatewayManager

logger = logging.getLogger(__name__)


def changed_entries(
    running: Mapping[str, str], new: Mapping[str, str], servers: Collection[str]
) -> dict[str, str] | None:
    """The new target entries of *servers*, or ``None`` when *new* moves anything else.

    *running* is the map the daemon serves and *new* the one a fresh rewrite
    produced. The swap applies only when both name the same routed servers,
    every entry of another server is unchanged, and each named server has one
    launch before and after; otherwise ``None``, and the caller restarts the
    daemon as before.
    """
    stems = {target_stem(s) for s in servers}
    if {target_env_stem(k) for k in running} != {target_env_stem(k) for k in new}:
        return None
    for env in (running, new):
        for stem in stems:
            # Agents that declare one server with different args: an open chat's
            # stub re-attaching under its old key falls back to the bare,
            # first-declared entry, which may be another agent's launch.
            if len({v for k, v in env.items() if target_env_stem(k) == stem}) > 1:
                return None
    for key in set(running) | set(new):
        if target_env_stem(key) not in stems and running.get(key) != new.get(key):
            return None
    return {k: v for k, v in new.items() if target_env_stem(k) in stems}


async def replace_targets(
    manager: GatewayManager, servers: Collection[str], new_env: Mapping[str, str]
) -> bool:
    """Send ``replace-targets`` for *servers*; True iff the daemon swapped them.

    *new_env* is the whole new target map; only the entries of *servers* are sent.
    On success the manager's spec takes *new_env*, so a respawn uses it.
    """
    stems = {target_stem(s) for s in servers}
    targets = {k: v for k, v in new_env.items() if target_env_stem(k) in stems}
    reply = await manager._control_roundtrip(
        {"type": "replace-targets", "servers": sorted(servers), "targets": targets}
    )
    if not reply or reply.get("type") != "targets-replaced":
        logger.warning(
            "mcp-gateway: the daemon did not replace the launch of %s (%s)",
            ", ".join(sorted(servers)),
            (reply or {}).get("reason") or (reply or {}).get("type") or "no answer",
        )
        return False
    manager._spec = dataclasses.replace(manager._spec, mcp_target_env=dict(new_env))
    return True
