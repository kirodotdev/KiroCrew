"""Swap the launch of servers a running gateway daemon already routes.

The client half of the daemon's ``replace-targets`` control frame
(``daemon.control._apply_replace_targets``). The gateway sends it when only the
launch of routed servers moved, instead of stopping the daemon and resetting every
open chat. The manager's spec is updated too, so a watchdog respawn bakes the new
map into the next daemon's environment.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from typing import TYPE_CHECKING, Any, Collection, Mapping

from kiro_crew.mcp_gateway.launch_approval import target_env_stem, target_stem
from kiro_crew.mcp_gateway.session_confinement import is_per_chat_env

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
) -> dict[str, Any] | None:
    """Send ``replace-targets`` for *servers*; the daemon's reply iff it swapped them.

    *new_env* is the whole new target map; only the entries of *servers* are sent.
    On success the manager's spec takes *new_env*, so a respawn uses it, and keeps every
    entry of its map that names no target (the owned-server offer,
    ``owned_targets.OFFER_ENV``); the reply names the sessions whose stubs registered for
    *servers* (:func:`chats_to_reset` reads it).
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
        return None
    kept = {
        k: v for k, v in (manager._spec.mcp_target_env or {}).items() if target_env_stem(k) is None
    }
    manager._spec = dataclasses.replace(manager._spec, mcp_target_env={**kept, **new_env})
    return reply


def chats_to_reset(sessions: Any, reply: Mapping[str, Any]) -> list[str]:
    """The open chats a target swap must reset: those that may hold a stub of a changed server.

    A chat's stub that registered before the swap re-attaches under its old pool
    key, so it would keep the old launch, args and env (and a changed handshake
    is refused for good). The daemon's reply names the sessions whose stubs
    registered for the swapped servers, by the digest of their stub session
    token. Every other chat keeps its MCP servers. A chat this cannot place is
    reset, as before the swap existed: a confined chat whose stubs run per chat
    (``session_confinement.PER_CHAT_ENV``), one whose provider carries no token, one
    the daemon's ledger lost (``unplaced``), and every chat when the ledger may
    have forgotten one (``complete`` false).
    """
    mounted = set(reply.get("mounted") or ()) | set(reply.get("unplaced") or ())
    complete = reply.get("complete") is True
    keys: list[str] = []
    for key in sorted(sessions.session_keys()):
        provider = sessions.get_provider(key)
        if provider is None:
            continue
        inner = getattr(provider, "client", None) or getattr(provider, "_client", None) or provider
        token = getattr(inner, "session_identity_token", "")
        # A confined chat's stubs run the server themselves and never register,
        # so the ledger cannot name it. The mark is on the client before a cold
        # start and on the shared runtime after it (``AcpSessionProvider._runtime``).
        holders = (
            inner,
            provider,
            getattr(inner, "_runtime", None),
            getattr(provider, "_runtime", None),
        )
        per_chat = any(is_per_chat_env(getattr(h, "_extra_env", None)) for h in holders)
        if (
            not complete
            or per_chat
            or not isinstance(token, str)
            or not token
            or hashlib.sha256(token.encode("utf-8", "replace")).hexdigest() in mounted
        ):
            keys.append(key)
    return keys
