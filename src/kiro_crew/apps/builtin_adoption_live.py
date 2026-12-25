"""Start a former built-in adopted while the gateway serves (see ``builtin_adoption``).

A pin whose wheel copy is gone is applied right after its fetch, after the boot pass
that registered every enabled app's resources and started its backend. :func:`bring_up`
runs that pass for the one app, through the steps an app update ends with. The hook
reconciler loads the app's hooks on its next tick, as for any enabled app.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger("kiro_crew.apps.builtin_adoption")


def _start_denied(name: str) -> str | None:
    """Why adopted *name* must not start now, or None. Blocking; fails closed.

    The boot pass's two checks for an app that is not a built-in: the ``apps``
    governance ceiling and the admission policy.
    """
    from kiro_crew.apps.admission import app_admission_denied
    from kiro_crew.apps.manager import _app_activation_denied, get_app_manifest

    try:
        return _app_activation_denied(name, fail_closed=True) or app_admission_denied(
            name, manifest=get_app_manifest(name), action="boot"
        )
    except Exception as exc:  # noqa: BLE001 - a check that cannot answer denies
        return f"governance/admission vetting raised: {exc}"


async def bring_up(name: str, state: Any) -> None:
    """Register adopted *name*'s resources, resync its crons and start its backend.

    A disabled app, and one governance or admission does not let start, gets none of
    it. Either way its config keys are published first, as at boot, and open dashboards
    re-read the app list last.
    """
    from kiro_crew.apps import manager, routes

    await asyncio.to_thread(manager.refresh_app_config_keys)
    async with manager.app_lifecycle_lock(name):
        if await routes._app_may_run_after_install(name):
            denied = await asyncio.to_thread(_start_denied, name)
            if denied:
                logger.warning("Adopted %s not started: %s", name, denied)
            else:
                registration = await routes._register_app_off_loop(name)
                if registration.errors:
                    logger.warning(
                        "Adopted %s registered with errors: %s", name, registration.errors
                    )
                crons = getattr(state, "crons", None)
                await routes._resync_app_crons_after_update(crons, name, "app_adoption")
                await routes._start_backend_after_install(name)
    routes._announce_app_ui_changed_to(state, name)  # an open page of the app reloads
    broadcast = getattr(state, "broadcast_ws", None)
    if broadcast is not None:
        broadcast("app_state", {"app": name})  # no ``enabled``: only the list is read again
