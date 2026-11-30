"""``ctx.refresh_agents``: rewrite an app's own agents while the owner's enable stands.

An app whose agents derive from something it changes at runtime (its MCP reach policy,
say) asks the gateway to rewrite those agents now rather than at the next boot. The
rewrite is ``bridges.refresh_app_agents`` for the context's own name, so it writes only
the agents that app's manifest declares, honours the execution admission gate, and
leaves an app that registers its own resources alone. No other app's agents are named.

It writes dispatchable agent configs, so it runs only while the owner's enable stands,
read from the sandbox-sealed marker (``host_exec_grants.host_exec_granted``), the same
source the pod gate and the app-token scope read, never from the app's own
``installed.json``, which code inside the sandbox can forge. A marker that is absent or
cannot be read is a refusal. The marker is read again after the rewrite: a disable that
landed meanwhile has this app's agents removed, so a refresh never leaves the agents of
a disabled app dispatchable.

The rewrite runs under the app's lifecycle lock, which serializes it with the gateway's
own disable, update and uninstall of that app, inside a fixed deadline. The lock is not
re-entrant, so a call from the app's own enable or disable hook answers ``timed_out``
instead of deadlocking, and the app cannot keep its own disable waiting. Seam level 22.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: :attr:`AgentRefresh.refused` when the owner's enable marker is absent or unreadable,
#: before the rewrite or after it.
NOT_ENABLED = "not_enabled"
#: :attr:`AgentRefresh.refused` when the lock and the rewrite did not finish in time.
TIMED_OUT = "timed_out"

#: The deadline for waiting on the lifecycle lock and rewriting, together. The same
#: ceiling ``ctx.lifecycle.admit`` gives an app over its own lifecycle lock.
REFRESH_TIMEOUT_SEC = 30.0


@dataclass(frozen=True)
class AgentRefresh:
    """What :func:`refresh_own_agents` did.

    ``refreshed`` names the agent configs rewritten (``<app>/<agent>``), ``declared``
    counts the agents the app's manifest declares, and ``refused`` is ``""`` when the
    rewrite ran, else :data:`NOT_ENABLED` or :data:`TIMED_OUT`. A rewrite that ran but
    wrote fewer agents than are declared (a skipped or unreadable agent file) has a
    shorter ``refreshed`` than ``declared``; a caller whose safety depends on every
    agent compares the two.
    """

    refreshed: tuple[str, ...] = ()
    declared: int = 0
    refused: str = ""


def _refresh_while_enabled(app_name: str) -> AgentRefresh:
    """The marker check, the rewrite and the second check. Blocking; under the lock."""
    from kiro_crew.apps import bridges, host_exec_grants

    if not host_exec_grants.host_exec_granted(app_name):
        return AgentRefresh(refused=NOT_ENABLED)
    manifest = bridges.get_app_manifest(app_name)
    declared = len(manifest.agents or ()) if manifest is not None else 0
    refreshed = tuple(bridges.refresh_app_agents(app_name))
    if not host_exec_grants.host_exec_granted(app_name):
        # A disable landed during the rewrite (the CLI disables from another
        # process, outside this lock): take back what this call just wrote.
        bridges._deregister_agents(app_name)
        return AgentRefresh(declared=declared, refused=NOT_ENABLED)
    return AgentRefresh(refreshed=refreshed, declared=declared)


async def refresh_own_agents(app_name: str) -> AgentRefresh:
    """Rewrite *app_name*'s declared agents while its owner's enable stands.

    Must be awaited on the gateway's event loop. The app name is the caller's own
    context name; this module is reached only through ``AppContext.refresh_agents``.
    An exception from the rewrite propagates after the lock is released.
    """
    from kiro_crew.apps import manager

    async def _under_lock() -> AgentRefresh:
        async with manager.app_lifecycle_lock(app_name):
            return await asyncio.to_thread(_refresh_while_enabled, app_name)

    try:
        return await asyncio.wait_for(_under_lock(), REFRESH_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        logger.warning("app %s: agent refresh timed out; nothing reported as refreshed", app_name)
        return AgentRefresh(refused=TIMED_OUT)
