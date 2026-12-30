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
import os
import time
from typing import Any

from kiro_crew import member_records
from kiro_crew.apps import protected_app_state, protected_app_ui
from kiro_crew.apps.execution import APP_NAME_RE
from kiro_crew.apps.manager_records import (
    _approved_grants_text,
    _parse_approved_grants,
    _restore_approved_grants,
)

logger = logging.getLogger(__name__)

#: How long one start waits, for all apps together, while another process changes them.
_LOCK_WAIT_SECONDS = 5.0


def before_update(
    name: str,
    grants: str | None,
    startup: str | None,
    owner_disabled: bool,
    *,
    new_grants: dict[str, list[str]] | None,
    turns_off: bool,
) -> dict[str, Any]:
    """What :func:`restore_outside_the_tree` needs to undo an update that starts now.

    *new_grants* and *turns_off* are what the update itself writes, so that anything else
    found after a kill is known to be a later change. A script copy an earlier kill left set aside is named, so it is never taken for the one
    this update sets aside.
    """
    return {
        "grants": grants,
        "startup": startup,
        "ownerDisabled": owner_disabled,
        "update": {
            "grants": None if new_grants is None else _approved_grants_text(new_grants),
            "turnsOff": turns_off,
        },
        "ui": {
            "copy": protected_app_ui.copy_root(name).exists(),
            "aside": sorted(p.name for p in protected_app_ui._set_aside_copies(name)),
        },
    }


def read_prior(name: str) -> dict[str, Any] | None:
    """What :func:`before_update` returned for the recorded update; ``None`` without one."""
    line = (protected_app_state._read_update_record(name) or "").partition("\n")[2]
    return json.loads(line) if line else None


def recorded_updates() -> list[str]:
    """The apps with a recorded update: none, unless one runs or was killed."""
    kind = protected_app_state.APP_UPDATE_TREES_KIND
    try:
        names = os.listdir(member_records.named_records_dir(kind))
    except FileNotFoundError:
        return []
    return sorted(name for name in names if APP_NAME_RE.fullmatch(name))


def _approved_by_both(before: str | None, now: str | None) -> str | None:
    """The approved set holding only what both stored sets approve.

    A family one of them lacks was never decided there, so the other's entries stand.
    """
    if before is None or now is None:
        return None
    try:
        old, new = (_parse_approved_grants(json.loads(text)) for text in (before, now))
    except ValueError:
        return None  # a damaged set approves nothing
    both = {
        family: [e for e in entries if e in new.get(family, entries)]
        for family, entries in {**new, **old}.items()
    }
    return _approved_grants_text(both)


def restore_outside_the_tree(name: str) -> None:
    """Put back what the killed update had replaced outside *name*'s folder. Idempotent.

    The gateway may have kept running after the kill, so a value that neither stood before
    the update nor is the update's own is somebody's later change. The tighter of the two
    then stands: an approval taken back stays back, one given since never reaches the old
    version, and an app turned off stays off. A startup approval that is gone stays gone:
    a revoke, which works without a record, looks the same as the update's own removal.

    Raises ``OSError``, or ``ValueError``, ``KeyError`` or ``TypeError`` for a record that
    does not hold what :func:`before_update` returned.
    """
    prior = read_prior(name)
    if prior is None:
        return  # recorded by a build that kept nothing beside the stem
    before, update = prior["grants"], prior["update"]
    now = protected_app_state.read_grants_text(name)
    if now not in (before, update["grants"]):
        before = _approved_by_both(before, now)
        # In the record first: a second try after a kill here would take this restore's own
        # write for the update's, and give back what it withholds.
        stem = protected_app_state.read_update_stem(name)
        protected_app_state.write_update_stem(name, stem, {**prior, "grants": before})
    _restore_approved_grants(name, before)
    if protected_app_state.read_startup_text(name) != prior["startup"]:
        protected_app_state.write_startup_text(name, None)
    turned_off = protected_app_state.owner_disabled(name) and not update["turnsOff"]
    protected_app_state.set_owner_disabled(name, bool(prior["ownerDisabled"]) or turned_off)
    ui = prior["ui"]
    aside = [p for p in protected_app_ui._set_aside_copies(name) if p.name not in ui["aside"]]
    if aside:
        protected_app_ui.restore(name, max(aside, key=lambda p: p.stat().st_mtime_ns))
    elif not ui["copy"]:
        protected_app_ui.restore(name, None)


def _recover(name: str, deadline: float) -> None:
    from kiro_crew.apps import manager

    with manager.app_record_lock(name, timeout=max(0.0, deadline - time.monotonic())):
        manager.recover_interrupted_adoption(name)


async def recover_all() -> None:
    """Run ``recover_interrupted_adoption`` for every app a killed update left behind.

    The gateway start awaits it, before its listener serves, because the next step takes
    the scheduled jobs off every app without a record. It lists one folder, which holds a
    file only while an update runs or after one was killed, whatever the number of apps. An
    app whose lock another process keeps past :data:`_LOCK_WAIT_SECONDS` is left for the
    next start; that step then keeps its jobs. Never raises.
    """
    from kiro_crew.apps import manager

    try:
        names = await asyncio.to_thread(recorded_updates)
    except Exception:  # noqa: BLE001 - recovery must not stop the start
        logger.warning("Could not list interrupted app updates", exc_info=True)
        return
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    for name in names:
        try:
            async with manager.app_lifecycle_lock(name):
                await asyncio.to_thread(_recover, name, deadline)
        except Exception:  # noqa: BLE001 - one app must not stop the others or the start
            logger.warning("Could not recover the interrupted update of %s", name, exc_info=True)
