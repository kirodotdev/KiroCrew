"""The runtime fabric's half of the broker's start at boot
(:mod:`kiro_crew.slack.gateway_runtime.mcp_broker`): gatewayd is up before the first chat
asks for it. Loaded only with the switch on.

gatewayd takes the servers it may start from its environment, and the gateway knows them
only once every agent file is rewritten. So the boot starts the process beside that work
(:func:`begin`), marked as one whose servers come later
(``http_listener.SERVERS_LATER_ENV``): it starts no server and lets each request wait
(``gatewayd_fabric.servers_known``). The broker's start then hands it the finished list
(:func:`take`) the way a running daemon's servers are changed (``target_replace``).

The early daemon is only a quicker start of the one the broker's start would spawn. Where
it cannot become exactly that one it is stopped, and the broker's start goes on as if there
had been none: its own election, spawn and retry. What may start is decided by the same pass,
with the same approvals, before the list is sent.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.launch_approval import LaunchApprovals
    from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec

logger = logging.getLogger("kiro_crew.slack.gateway_runtime.mcp_broker")


class _Early:
    """The early daemon: the task that starts it and, once built, its manager."""

    def __init__(self, cfg: Any, owner_port: object) -> None:
        self.manager: GatewayManager | None = None
        self.started = asyncio.create_task(
            self._start(cfg, owner_port), name="mcp-gateway-early-start"
        )

    async def _start(self, cfg: Any, owner_port: object) -> bool:
        """Whether a daemon this gateway spawned answers; a failure only logs."""
        from kiro_crew.mcp_gateway.manager import GatewayManager

        try:
            manager = GatewayManager(await asyncio.to_thread(_spec_without_servers, cfg))
            if type(owner_port) is int and owner_port > 0:
                manager.set_owner_port(owner_port)
            self.manager = manager
            # Not one it adopted: only the broker's start, which has the servers, can tell
            # whether another gateway's daemon serves them.
            return await manager.start() and manager.is_running
        except Exception:  # noqa: BLE001 -- the broker's own start follows
            logger.warning("mcp-gateway: could not start the daemon early", exc_info=True)
            return False

    async def end(self) -> None:
        """Stop it, also in the middle of its start."""
        if self.manager is None:
            self.started.cancel()
        else:
            await self.manager.shutdown()
        await asyncio.wait({self.started})


def _spec_without_servers(cfg: Any) -> GatewaySpec:
    """The spec the broker's start is going to build, but for its servers. BLOCKING.

    Every field is the setting of its name, except those the broker's start derives.
    :func:`take` compares the two, so a difference costs a second spawn and nothing else.
    """
    from kiro_crew.mcp_gateway import http_listener, owned_targets
    from kiro_crew.mcp_gateway.admission import derive_resident_ceiling, derive_spawn_gate_ceiling
    from kiro_crew.mcp_gateway.launch_approval import pin_gateway_part
    from kiro_crew.mcp_gateway.launch_resolve import rewrite_kwargs
    from kiro_crew.mcp_gateway.manager import GatewaySpec
    from kiro_crew.subagent import subagent_count_ceiling

    cfg_gw = cfg.mcp_gateway
    stubs = frozenset(cfg_gw.stub_servers)
    pin_gateway_part()
    inputs = rewrite_kwargs(cfg, stubs)
    offered = owned_targets.names_to_offer(cfg_gw, stubs)
    names = [f.name for f in dataclasses.fields(GatewaySpec)]
    settings = {name: getattr(cfg_gw, name) for name in names if hasattr(cfg_gw, name)}
    derived = {
        "socket_path": inputs["socket_path"],
        "backend_work_dir": str(inputs.get("work_dir") or ""),
        "max_backends": derive_resident_ceiling(cfg_gw.max_backends, len(stubs | offered)),
        "spawn_concurrency_max": derive_spawn_gate_ceiling(
            cfg_gw.spawn_concurrency_max, subagent_count_ceiling(cfg)
        ),
        "mcp_target_env": {
            http_listener.SERVERS_LATER_ENV: "1",
            **owned_targets.offer_env(offered),
        },
        "keep_alive_servers": (),
    }
    return GatewaySpec(**{**settings, **derived})


def begin(orchestrator: Any) -> None:
    """Start gatewayd while the servers it is going to serve are still worked out.

    Not where the broker's start spawns none (no server has a stub, no support on this
    platform, a broker is up already), nor while a start after a crash is spread out. Nor
    with a target in this process's own environment or in ``agent.env``, which the spawn
    lays over it: a daemon has that one from its first moment, and takes no other for the
    same server."""
    from kiro_crew.dashboard.cautious_boot import start_is_staggered
    from kiro_crew.mcp_gateway import is_gateway_supported
    from kiro_crew.mcp_gateway.launch_approval import target_env_stem

    cfg = orchestrator._cfg
    if (
        not cfg.mcp_gateway.stub_servers
        or not is_gateway_supported()
        or orchestrator._mcp_gateway_manager is not None
        or orchestrator._mcp_gateway_pending is not None
        or start_is_staggered()
        or any(target_env_stem(name) for name in (*os.environ, *cfg.agent.env))
    ):
        return
    owner_port = getattr(orchestrator.dashboard_state, "_listener_bound_port", 0)
    orchestrator._mcp_gateway_early = _Early(cfg, owner_port)


async def take(
    orchestrator: Any, manager: GatewayManager, approvals: LaunchApprovals, stubs: frozenset[str]
) -> GatewayManager:
    """The manager the broker's start goes on with: the early daemon's, once that daemon
    serves what *manager*'s would; else *manager*, with the early daemon stopped."""
    early = getattr(orchestrator, "_mcp_gateway_early", None)
    if early is None:
        return manager
    why_not = await _hand_over(orchestrator, early, manager, approvals, stubs)
    if why_not:
        logger.info("mcp-gateway: the daemon starts again with its servers: %s", why_not)
        await _end(orchestrator)
        return manager
    orchestrator._mcp_gateway_early = None
    return early.manager


async def _hand_over(
    orchestrator: Any,
    early: _Early,
    manager: GatewayManager,
    approvals: LaunchApprovals,
    stubs: frozenset[str],
) -> str:
    """Give the early daemon *manager*'s servers and spec; why it cannot have them, or ``""``."""
    from kiro_crew.mcp_gateway import http_listener
    from kiro_crew.mcp_gateway.launch_approval import target_env_stem
    from kiro_crew.mcp_gateway.target_replace import plan_swap, replace_targets
    from kiro_crew.mcp_utils import mcp_server_alias

    await asyncio.wait({early.started})
    held, final = early.manager, manager._spec
    if held is None or not early.started.result():
        return "the early one did not come up"
    targets = {k: v for k, v in final.mcp_target_env.items() if target_env_stem(k)}
    others = {k: v for k, v in final.mcp_target_env.items() if k not in targets}
    spawned_as = dataclasses.replace(
        final,
        mcp_target_env={http_listener.SERVERS_LATER_ENV: "1", **others},
        keep_alive_servers=(),
    )
    if held._spec != spawned_as or held.owner_port != manager.owner_port:
        return "a setting it was spawned with has changed"
    # A target is keyed by the name in the agent file, which can be either form.
    swap = plan_swap({}, targets, {n for s in stubs for n in (s, mcp_server_alias(s))})
    if swap is None or not swap.servers:
        return "its servers cannot be added to a running daemon" if targets else "it has no target"
    # A spawn takes any text. A frame with a name over 256 characters, or with text that does
    # not print, is refused, and a refusal is a warning and a denied audit row.
    names = (*swap.servers, *final.keep_alive_servers)
    if max(map(len, names)) > 256 or not all(map(str.isprintable, (*names, *targets.values()))):
        return "a name or a launch is one it takes only at its spawn"
    # Before the daemon is told: it takes only a launch the store on disk approves.
    if not await orchestrator._save_launch_approvals(approvals):
        return "the launch approvals could not be saved"
    daemon = held._process
    if await replace_targets(held, swap, targets, keep_alive=final.keep_alive_servers) is None:
        return "the early one did not take them"
    if (
        orchestrator._mcp_gateway_early is not early
        or held._process is not daemon
        or not held.is_running
    ):
        return "the early one went away"
    # From here a respawn bakes the servers into the next daemon's environment.
    held._spec = final
    return ""


async def drop(orchestrator: Any) -> None:
    """Stop an early daemon no broker's start took: this boot has no broker.

    A chat then starts on its own servers at once, as it does where none was spawned."""
    early = await _end(orchestrator)
    if early is not None and early.manager is not None:
        from kiro_crew.mcp_gateway import http_listener

        http_listener.note_missed(str(early.manager.socket_path))


async def _end(orchestrator: Any) -> _Early | None:
    """Stop the early daemon, if there is one, and answer it."""
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    early = getattr(orchestrator, "_mcp_gateway_early", None)
    if early is not None:
        orchestrator._mcp_gateway_early = None
        # Through a cancel too: a gateway that stops now leaves no process behind.
        await run_to_completion(early.end())
    return early
