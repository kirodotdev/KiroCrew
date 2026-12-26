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
own disable, update and uninstall of that app. Once the lock is taken it is held until
the rewrite's worker thread has returned, even when the caller's deadline passes first:
releasing it early would let a disable run its deregistration and finish while the
worker is still writing, and the worker would then leave a disabled app's agents in
place. The deadline bounds only what the caller waits for. Waiting for the lock is
abandoned at the deadline, so a call from the app's own enable or disable hook (the
lock is not re-entrant) answers ``timed_out`` instead of deadlocking. The start the
gateway makes of the app lends its lock to the call (``boot_start.own_lock``) and waits
for the rewrite, so there it runs at once. A rewrite that is
still running at the deadline also answers ``timed_out`` and finishes on its own, and a
disable that arrives meanwhile waits for it, which is bounded by one rewrite of the
app's own agent files.

Every refusal is recorded in the Security Event Log as the host records an admission
decision: one ``app_execution_admission`` denial with the app as the caller, for the
marker refusal before the rewrite, the marker refusal after it, and a lock that was not
free in time. A rewrite still running at the deadline is not a refusal: its own marker
checks record one if it ends refused. Seam level 22.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: :attr:`AgentRefresh.refused` when the owner's enable marker is absent or unreadable,
#: before the rewrite or after it.
NOT_ENABLED = "not_enabled"
#: :attr:`AgentRefresh.refused` when the lock and the rewrite did not finish in time.
TIMED_OUT = "timed_out"

#: How long the caller waits for the lock and the rewrite together. The same ceiling
#: ``ctx.lifecycle.admit`` gives an app over its own lifecycle lock. It never cuts the
#: rewrite short: a rewrite still running at the deadline keeps the lock until it ends.
REFRESH_TIMEOUT_SEC = 30.0

#: Rewrites in flight, kept referenced until their worker returns and they release the
#: lock, including one whose caller stopped waiting or was cancelled.
_IN_FLIGHT: set[asyncio.Future[AgentRefresh]] = set()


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


#: The admission record's ``resources`` for this action, in the form
#: ``apps.execution.app_execution_denied`` writes (``action=<name>``).
_AUDIT_RESOURCES = f"action={'agent_refresh'!r}"


def _audit_refusal(app_name: str, error: str) -> None:
    """One app-scoped denial row, written as the host's admission decisions write them.

    ``app_execution_admission`` with the app as the caller, the source an in-process
    app context's own calls carry, and the reason. Best effort, as the host's
    admission audit is: the refusal stands whether or not the row could be written.
    """
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=app_name,
            operation="app_execution_admission",
            outcome="denied",
            source="app_context",
            resources=_AUDIT_RESOURCES,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the refusal must survive audit unavailability
        logger.debug("agent refresh denial audit failed", exc_info=True)


def _refresh_while_enabled(app_name: str) -> AgentRefresh:
    """The marker check, the rewrite and the second check. Blocking; under the lock."""
    from kiro_crew.apps import bridges, host_exec_grants

    if not host_exec_grants.host_exec_granted(app_name):
        _audit_refusal(app_name, "app not enabled by the owner")
        return AgentRefresh(refused=NOT_ENABLED)
    manifest = bridges.get_app_manifest(app_name)
    declared = len(manifest.agents or ()) if manifest is not None else 0
    refreshed = tuple(bridges.refresh_app_agents(app_name))
    if not host_exec_grants.host_exec_granted(app_name):
        # A disable landed during the rewrite (the CLI disables from another
        # process, outside this lock): take back what this call just wrote.
        bridges._deregister_agents(app_name)
        _audit_refusal(app_name, "app disabled during the agent refresh; its agents were removed")
        return AgentRefresh(declared=declared, refused=NOT_ENABLED)
    return AgentRefresh(refreshed=refreshed, declared=declared)


async def _rewrite_then_release(lock: Any, app_name: str) -> AgentRefresh:
    """Run the rewrite on a worker thread, then release *lock*, whatever happens."""
    try:
        return await asyncio.to_thread(_refresh_while_enabled, app_name)
    finally:
        lock.release()


def _log_late_failure(app_name: str, rewrite: asyncio.Future[AgentRefresh]) -> None:
    """Log the failure of a rewrite whose caller stopped waiting, which no caller saw."""
    if not rewrite.cancelled() and rewrite.exception() is not None:
        logger.warning(
            "app %s: an agent refresh that outlived its caller failed",
            app_name,
            exc_info=rewrite.exception(),
        )


async def refresh_own_agents(app_name: str) -> AgentRefresh:
    """Rewrite *app_name*'s declared agents while its owner's enable stands.

    Must be awaited on the gateway's event loop. The app name is the caller's own
    context name; this module is reached only through ``AppContext.refresh_agents``.
    An exception from a rewrite the caller is still waiting for propagates, after the
    lock is released.
    """
    from kiro_crew.apps.boot_start import own_lock

    loop = asyncio.get_running_loop()
    deadline = loop.time() + REFRESH_TIMEOUT_SEC
    lock = own_lock(app_name)
    try:
        await asyncio.wait_for(lock.acquire(), REFRESH_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        logger.warning("app %s: agent refresh timed out waiting for the app's lock", app_name)
        _audit_refusal(app_name, "the app's lifecycle lock was not free within the deadline")
        return AgentRefresh(refused=TIMED_OUT)
    # From here the lock is released only by the task below, after its worker returns.
    rewrite = asyncio.ensure_future(_rewrite_then_release(lock, app_name))
    _IN_FLIGHT.add(rewrite)
    rewrite.add_done_callback(_IN_FLIGHT.discard)
    try:
        return await asyncio.wait_for(asyncio.shield(rewrite), max(deadline - loop.time(), 0.0))
    except asyncio.TimeoutError:
        rewrite.add_done_callback(lambda done: _log_late_failure(app_name, done))
        logger.warning(
            "app %s: agent refresh still running at its deadline; it keeps the app's lock"
            " until it finishes",
            app_name,
        )
        return AgentRefresh(refused=TIMED_OUT)
