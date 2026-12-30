"""What brings an app back after a kill in the middle of its update.

``manager_adopt.recover_interrupted_adoption`` puts the old files and record back. This
module keeps the rest: what an update replaces outside the app's folder (approved
permissions, startup approval, the owner's disable, the UI script copy), and the run over
every app at a gateway start. A module of its own, imported where it is used, because every
MCP server process loads the app manager at its start.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from kiro_crew.apps import protected_app_state, protected_app_ui

logger = logging.getLogger(__name__)


def before_update(
    name: str, grants: str | None, startup: str | None, owner_disabled: bool
) -> dict[str, Any]:
    """What :func:`restore_outside_the_tree` needs to undo an update that starts now.

    A script copy an earlier kill left set aside is named, so it is never taken for the one
    this update sets aside.
    """
    return {
        "grants": grants,
        "startup": startup,
        "ownerDisabled": owner_disabled,
        "ui": {
            "copy": protected_app_ui.copy_root(name).exists(),
            "aside": sorted(p.name for p in protected_app_ui._set_aside_copies(name)),
        },
    }


def read_prior(name: str) -> dict[str, Any] | None:
    """What :func:`before_update` returned for the recorded update; ``None`` without one."""
    line = (protected_app_state._read_update_record(name) or "").partition("\n")[2]
    return json.loads(line) if line else None


def restore_outside_the_tree(name: str) -> None:
    """Put back what the killed update had replaced outside *name*'s folder. Idempotent.

    Raises ``OSError``, or ``ValueError``, ``KeyError`` or ``TypeError`` for a record that
    does not hold what :func:`before_update` returned.
    """
    prior = read_prior(name)
    if prior is None:
        return  # recorded by a build that kept nothing beside the stem
    from kiro_crew.apps.manager_records import _restore_approved_grants

    _restore_approved_grants(name, prior["grants"])
    protected_app_state.write_startup_text(name, prior["startup"])
    protected_app_state.set_owner_disabled(name, bool(prior["ownerDisabled"]))
    ui = prior["ui"]
    aside = [p for p in protected_app_ui._set_aside_copies(name) if p.name not in ui["aside"]]
    if aside:
        protected_app_ui.restore(name, max(aside, key=lambda p: p.stat().st_mtime_ns))
    elif not ui["copy"]:
        protected_app_ui.restore(name, None)


async def recover_all() -> None:
    """Run ``recover_interrupted_adoption`` for every app a killed update left behind.

    The gateway start awaits it before it reads which apps are installed: an app without
    its record loses its scheduled jobs there. A start with nothing left behind lists the
    apps folder and the staging folder and opens no file. Never raises.
    """
    from kiro_crew.apps import manager

    try:
        names = await asyncio.to_thread(manager.swap_leftover_names)
    except Exception:  # noqa: BLE001 - recovery must not stop the start
        logger.warning("Could not list interrupted app updates", exc_info=True)
        return
    for name in names:
        try:
            async with manager.app_lifecycle_lock(name):
                await asyncio.to_thread(manager.recover_interrupted_adoption, name)
        except Exception:  # noqa: BLE001 - one app must not stop the others or the start
            logger.warning("Could not recover the interrupted update of %s", name, exc_info=True)
