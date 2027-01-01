"""Change which servers a running gateway daemon routes, and their launches, in place.

The client half of the daemon's ``replace-targets`` control frame
(``daemon.control._apply_replace_targets``). The gateway sends it when a server was
added to the routed set, left it, or got a new launch, instead of stopping the daemon,
which fails every call that does not end within the stop's drain, whatever server it
runs on. The manager's spec is updated too, so a watchdog respawn bakes the new map
into the next daemon's environment.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from typing import TYPE_CHECKING, Any, Collection, Mapping

from kiro_crew.mcp_gateway.launch_approval import target_env_stem, target_stem
from kiro_crew.mcp_gateway.session_confinement import is_per_chat_env
from kiro_crew.mcp_hot_reload import provider_reinjects_mcp, provider_relaunches_for_mcp
from kiro_crew.mcp_utils import mcp_server_alias

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.manager import GatewayManager

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class TargetSwap:
    """What one ``replace-targets`` frame changes: names per kind, and the new entries."""

    #: Routed before and after, with one launch each time.
    changed: tuple[str, ...] = ()
    #: Routed only after.
    added: tuple[str, ...] = ()
    #: Routed only before.
    dropped: tuple[str, ...] = ()
    #: The target entries of ``changed`` and ``added``.
    targets: Mapping[str, str] = dataclasses.field(default_factory=dict)

    @property
    def servers(self) -> list[str]:
        """Every server the daemon is told about; empty when it has nothing to change."""
        return sorted({*self.changed, *self.added, *self.dropped})


def plan_swap(
    running: Mapping[str, str],
    new: Mapping[str, str],
    servers: Collection[str],
    others: Collection[str] = (),
) -> TargetSwap | None:
    """How the daemon gets from *running* to *new*, or ``None`` when it cannot in place.

    *running* is the map the daemon serves and *new* the one a fresh rewrite produced.
    Every entry of a server not in *servers* must be the same in both. A named server
    with entries in neither map (its command does not resolve, say) needs nothing from
    the daemon and is in no list of the answer. *others* are the servers that stay as they
    are: names that differ only in ``-`` and ``_`` share their entries, so one of them
    cannot change alone, nor can one of two names with one slash-free form go. On ``None`` the caller restarts the daemon.
    """
    stems = {target_stem(s) for s in servers}
    if len(stems) < len(set(servers)) or stems & {target_stem(o) for o in others}:
        return None
    for key in set(running) | set(new):
        if target_env_stem(key) not in stems and running.get(key) != new.get(key):
            return None
    before, after = (
        {stem: {v for k, v in env.items() if target_env_stem(k) == stem} for stem in stems}
        for env in (running, new)
    )
    if any(before[s] and after[s] and len(before[s]) + len(after[s]) > 2 for s in stems):
        # Agents that declare one server with different args: an open chat's stub
        # re-attaching under its old key falls back to the bare, first-declared entry,
        # which may be another agent's launch.
        return None
    named = sorted(set(servers))
    swap = TargetSwap(
        changed=tuple(s for s in named if before[target_stem(s)] and after[target_stem(s)]),
        added=tuple(s for s in named if after[target_stem(s)] and not before[target_stem(s)]),
        dropped=tuple(s for s in named if before[target_stem(s)] and not after[target_stem(s)]),
        targets={k: v for k, v in new.items() if target_env_stem(k) in stems},
    )
    gone, kept = (
        {mcp_server_alias(s) for s in names} for names in (swap.dropped, swap.changed + swap.added)
    )
    # The daemon knows a dropped server by its slash-free name, so it would refuse the
    # calls of the other one too.
    return None if gone & kept else swap


def launches_not_taken_in_place(
    running: Mapping[str, str], entries: Mapping[str, object]
) -> list[str]:
    """The servers in *entries* whose launch a daemon serving *running* cannot take in place.

    *entries* are server entries an agent spec is about to carry. A server the daemon
    holds no target for is added in place, and one whose launch it already serves needs
    nothing from it. Any other launch is a second launch beside the one held, which
    :func:`plan_swap` refuses, so taking it restarts the daemon. That counts a launch
    replacing the only one held too: who else declares the held launch is not known here.
    BLOCKING: resolves each command as the rewriter does.
    """
    import shlex

    from kiro_crew.mcp_gateway.rewriter_launch import _resolve_target_command, _spec_args

    out = []
    for name, entry in entries.items():
        stem = target_stem(name)
        held = {v for k, v in running.items() if target_env_stem(k) == stem}
        if not held or not isinstance(entry, dict):
            continue
        env = entry.get("env")
        command = _resolve_target_command(
            str(entry.get("command") or ""), env if isinstance(env, dict) else {}, None
        )
        # Spelled as the rewriter spells a target (``rewriter_env``).
        if command and " ".join(shlex.quote(p) for p in [command, *_spec_args(entry)]) not in held:
            out.append(name)
    return sorted(out)


async def replace_targets(
    manager: GatewayManager,
    swap: TargetSwap,
    new_env: Mapping[str, str],
    *,
    keep_alive: Collection[str] | None = None,
) -> dict[str, Any] | None:
    """Send *swap* to the daemon; its reply iff it applied it.

    *new_env* is the whole new target map; only the entries of *swap* are sent, and
    nothing is when it changes nothing for the daemon. *keep_alive* is the new list of
    servers whose idle backend stays (``None``: as it was). On success the manager's
    spec takes *new_env* and that list, so a respawn uses them, and keeps every entry of
    its map that names no target (the owned-server offer, ``owned_targets.OFFER_ENV``);
    the reply names the sessions whose stubs registered for a changed or dropped server
    (:func:`chats_to_reset` reads it).
    """
    servers = swap.servers
    if not servers:
        return {"type": "targets-replaced", "servers": [], "complete": True}
    # ``added`` and ``dropped`` are named in ``servers`` too: a daemon that only swaps
    # launches refuses a name it does not route, and one with no new entry, so it never
    # answers that it applied a change it does not know.
    frame: dict[str, Any] = {
        "type": "replace-targets",
        "servers": servers,
        "targets": dict(swap.targets),
        "added": sorted(swap.added),
        "dropped": sorted(swap.dropped),
    }
    if keep_alive is not None:
        frame["keep_alive"] = sorted(keep_alive)
    reply = await manager._control_roundtrip(frame)
    if not reply or reply.get("type") != "targets-replaced":
        logger.warning(
            "mcp-gateway: the daemon did not change %s in place (%s)",
            ", ".join(servers),
            (reply or {}).get("reason") or (reply or {}).get("type") or "no answer",
        )
        return None
    kept = {
        k: v for k, v in (manager._spec.mcp_target_env or {}).items() if target_env_stem(k) is None
    }
    spec = dataclasses.replace(manager._spec, mcp_target_env={**kept, **new_env})
    if keep_alive is not None:
        spec = dataclasses.replace(spec, keep_alive_servers=tuple(sorted(keep_alive)))
    manager._spec = spec
    return reply


def chats_without_the_added(sessions: Any) -> list[str]:
    """The open chats that get an added server, or one they run themselves, only from a reset.

    A chat that re-sends its MCP projection, or relaunches, at its next turn
    (``mcp_hot_reload``) takes the rewritten overlay there. Any other chat got its stubs
    when it started.
    """
    keys = []
    for key in sorted(sessions.session_keys()):
        provider = sessions.get_provider(key)
        if provider is not None and not (
            provider_reinjects_mcp(provider) or provider_relaunches_for_mcp(provider)
        ):
            keys.append(key)
    return keys


def chats_to_reset(sessions: Any, reply: Mapping[str, Any]) -> list[str]:
    """The open chats that may hold a stub of a changed or dropped server.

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
