"""The restarter of each part a setting restarts alone (``config.component_restart``).

:data:`RESTARTERS` maps every part name in
:data:`~kiro_crew.config.component_parts.PARTS` that a schema field names to the
function that restarts it, and the gateway's constructor registers them all with
:func:`register_restarters`. A restarter takes the orchestrator and the
:class:`~kiro_crew.config.live.ConfigChange`, checks the change at once, and
returns the work that restarts its part from the saved settings, or ``None`` when
there is nothing to wait for. Everything else keeps running. The work runs on the
gateway's :class:`~kiro_crew.config.component_restart.PartRestarts` queue, one
restart at a time. ``test_every_component_field_has_a_registered_restarter`` fails
a field that names a part with no restarter here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Iterator
from types import MappingProxyType
from typing import Any, Mapping

from kiro_crew.config import live
from kiro_crew.config.component_parts import PARTS
from kiro_crew.config.component_restart import PartRestarts, Restarter, register_component
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.resolution import degraded_now
from kiro_crew.config.schema import restarts_component

logger = logging.getLogger(__name__)


def _restart_cron_pool(orch: Any, change: ConfigChange) -> Awaitable[None]:
    """Size the cron pool to ``cron.max_workers``: a new pool for the next job.

    The old pool is shut down without waiting for its jobs. The new one starts its
    threads as it is built, so that runs off the gateway's event loop.
    """
    if "cron" in degraded_now(change.new):
        raise ConfigDeferred(change.under("cron.max_workers"))
    from kiro_crew.executors import size_cron_pool_for_gateway

    return asyncio.to_thread(size_cron_pool_for_gateway, change.new.cron.max_workers)


#: Open while a key route applies its own sign-in write (:func:`engines_retired_by_caller`).
_caller_retires = 0


@contextlib.contextmanager
def engines_retired_by_caller() -> Iterator[None]:
    """Leave the engines to the caller for a sign-in write it applies inside this block.

    The key routes (``kas_api_key``) know the sign-in before and after their write,
    so they retire the engines themselves, and only when that moved. A change the
    watcher dispatches meanwhile retires nothing here: one sweep per save.
    """
    global _caller_retires
    _caller_retires += 1
    try:
        yield
    finally:
        _caller_retires -= 1


def _restart_kas_engines(orch: Any, change: ConfigChange) -> Awaitable[None] | None:
    """Move every Kiro engine chat to a new process at its next turn, on the new settings.

    The sweep a sign-in kind switch runs (``kas_api_key``): every Kiro session is
    marked for its next turn and no child is cancelled; engine processes take no
    new chat, and the warm pool and companion runtimes drain. The sweep drops each
    marked chat's engine session pointer, so its successor replays the chat's
    history. A marked chat is replaced at its own next claim, so it does not keep
    the sweep open (``settle_flagged``). With no session manager up, nothing runs.
    """
    if _caller_retires:
        return None
    if "agent" in degraded_now(change.new):
        raise ConfigDeferred(_own(change, "kas_engines"))
    retire = getattr(getattr(orch, "sessions", None), "retire_kiro_identity_sessions", None)
    if retire is None:
        return None
    return _retire_kas_engines(orch, retire)


async def _retire_kas_engines(orch: Any, retire: Any) -> None:
    read = getattr(getattr(orch, "_boot_kiro_service", None), "current_identity_fingerprint", None)
    fingerprint = await read(allow_cached=False) if read is not None else ""
    await retire(
        fingerprint=fingerprint, spare_children=True, defer_sessions=True, settle_flagged=True
    )


#: The broker settings MCP Management writes and applies by itself
#: (``PARTS["mcp_broker"].in_place``), each with the apply a Share press runs. The
#: deprecated alias ``poolable_servers`` counts only where ``stub_servers`` is
#: unwritten, and ``stub_overrides`` is also written by the auto-share of a declared
#: server. A change to these alone needs no new daemon: the handler has applied it,
#: the running daemon takes an added or dropped server in place, and the apply here is
#: a no-op once the broker serves the configured set. Every other broker setting is read by the
#: daemon when it starts.
_ROUTED = PARTS["mcp_broker"].in_place


def _restart_mcp_broker(orch: Any, change: ConfigChange) -> Awaitable[None] | None:
    """Restart the MCP broker on the saved settings: the stop-then-start a Share press runs.

    ``_apply_mcp_stub`` stops the daemon, starts one from the saved config with the
    configured set, and resets open chats through ``reset_sessions``, which keeps each
    conversation and resets a busy chat when its turn ends. A change to the
    :data:`_ROUTED` settings alone is the Share press's own apply, in place first,
    which leaves a broker already serving the configured set as it is. A working-folder
    answer or launch binding the broker does not serve yet names its server, which
    the running daemon takes in place or the broker restarts for, as an approved
    launch does: the routed set may not move at all. A start that does not come up
    is retried by the broker's own loop and reported here, not stopped again each
    tick.
    """
    if {"mcp_gateway", "mcp"} & degraded_now(change.new):
        raise ConfigDeferred(_own(change, "mcp_broker"))
    apply = getattr(orch, "_apply_mcp_stub", None)
    if apply is None:
        return None
    routed = frozenset().union(*(change.under(path) for path in _ROUTED))
    return _apply_broker(
        apply,
        restart=bool(_own(change, "mcp_broker") - routed),
        servers=_folder_answers_not_served(orch, change.new),
    )


def _folder_answers_not_served(orch: Any, cfg: Any) -> frozenset[str]:
    """The servers whose ``cwd_use`` answer or binding differs from the broker's.

    The broker's are the rewrite inputs its last start or in-place pass applied, so
    a Share press that applied its answer names nothing here. With no broker serving,
    the next start reads the saved answers.
    """
    served = getattr(orch, "_mcp_rewrite_inputs", None)
    if not served:
        return frozenset()
    gw = cfg.mcp_gateway
    names: set[str] = set()
    for key, now in (("cwd_answers", gw.cwd_use), ("cwd_bindings", gw.cwd_use_launch)):
        was = dict(served.get(key) or {})
        names |= {n for n in {*was, *now} if was.get(n) != now.get(n)}
    return frozenset(names)


async def _apply_broker(apply: Any, *, restart: bool, servers: frozenset[str]) -> None:
    if servers:
        result = await apply(restart=restart, servers=sorted(servers), launch_approved=True)
    else:
        result = await apply(restart=restart)
    if not result.get("applied", True):
        logger.warning(
            "Restarting the MCP broker for changed settings: its start did not come up; "
            "it is retried, and chats reach their MCP servers directly meanwhile"
        )


def _restart_mcp_subscriptions(orch: Any, change: ConfigChange) -> Awaitable[object]:
    """Restart the resource subscription service on ``change.new``, the broker kept."""
    if "mcp_gateway" in degraded_now(change.new):
        raise ConfigDeferred(_own(change, "mcp_subscriptions"))
    from kiro_crew.dashboard import mcp_subscription_switches

    return mcp_subscription_switches.restart_resource_subscriptions(orch, change.new)


def _own(change: ConfigChange, name: str) -> frozenset[str]:
    """The changed paths that belong to part *name*."""
    return frozenset(p for p in change.changed if restarts_component(p) == name)


RESTARTERS: Mapping[str, Restarter] = MappingProxyType(
    {
        "cron_pool": _restart_cron_pool,
        "kas_engines": _restart_kas_engines,
        "mcp_broker": _restart_mcp_broker,
        "mcp_subscriptions": _restart_mcp_subscriptions,
    }
)


def register_restarters(
    owner: object, queue: PartRestarts | None = None
) -> list[live.Subscription]:
    """Subscribe every part's restarter on the process watcher, acting on *owner*.

    Their work shares *queue* (one of its own when none is given), so a restart of
    one part never overlaps a restart of another.
    """
    restarts = queue if queue is not None else PartRestarts()
    return [
        register_component(name, owner, restart, queue=restarts)
        for name, restart in RESTARTERS.items()
    ]
