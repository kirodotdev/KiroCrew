"""Start a former built-in adopted while the gateway serves (see ``builtin_adoption``).

A pin whose wheel copy is gone is applied right after its fetch, past the boot pass
that registers every enabled app's resources and starts its backend. :func:`bring_up`
does that for the one app, through the steps an app update ends with, then loads its
hooks through ``hook_reconcile``, whose signature record keeps the next tick off them.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger("kiro_crew.apps.builtin_adoption")


async def bring_up(name: str, state: Any) -> None:
    """Register adopted *name*'s resources, start its backend and load its hooks.

    A disabled app, and one governance does not let activate, gets none of it. Either way
    its config keys are published first, as at boot, and open dashboards re-read the app
    list last: the page they then mount calls the routes the hooks register.
    """
    from kiro_crew.apps import hook_reconcile, manager, routes

    await asyncio.to_thread(manager.refresh_app_config_keys)
    async with manager.app_lifecycle_lock(name):
        if await routes._app_may_run_after_install(name):
            denied = await asyncio.to_thread(manager._app_activation_denied, name, fail_closed=True)
            if denied:
                logger.warning("App %s not started: blocked by governance: %s", name, denied)
            else:
                await routes._prune_dropped_resources(name)
                registration = await routes._register_app_off_loop(name)
                if registration.errors:
                    logger.warning(
                        "Adopted %s registered with errors: %s", name, registration.errors
                    )
                crons = getattr(state, "crons", None)
                await routes._resync_app_crons_after_update(crons, name, "app_adoption")
                await routes._start_backend_after_install(name)
    # Takes the lock itself, and re-reads the record and asks governance again under it.
    await hook_reconcile._reconcile_app(name, None)
    routes._announce_app_ui_changed_to(state, name)  # an open launch page re-reads its app
    broadcast = getattr(state, "broadcast_ws", None)
    if broadcast is not None:
        broadcast("app_state", {"app": name})  # no ``enabled``: only the list is read again
