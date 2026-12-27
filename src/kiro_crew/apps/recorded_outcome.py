"""The outcome of an app install, update or registration whose record is on disk."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.apps.manager import AppResult

logger = logging.getLogger(__name__)


def keep_declarations(name: str) -> None:
    """Make what outlives *name*'s manifest match it: credential masks and read-only dirs.

    Best effort: the update and the uninstall refresh both again, strictly, before they
    move the manifest or the data.
    """
    # Deferred: the manager owners import this module.
    from kiro_crew.apps import agent_readonly_dirs, credential_masks  # noqa: PLC0415

    try:
        credential_masks.remember_declaration(name)
    except OSError:
        logger.warning("could not record %s's credential masks", name, exc_info=True)
    try:
        agent_readonly_dirs.remember_declaration(name)
    except OSError:
        logger.warning("could not record %s's agent read-only dirs", name, exc_info=True)


def finish_recorded(name: str, version: str, finish: Callable[[], AppResult]) -> AppResult:
    """Run *finish*, the steps after *name*'s record was written, and return its result.

    The record stands whatever happens in them, so the result says so
    (``record_written``), and a step that raises is reported as a failure of a version
    that is in place.
    """
    # Deferred: the manager owners import this module.
    from kiro_crew.apps.manager import AppResult  # noqa: PLC0415

    try:
        return replace(finish(), record_written=True)
    except Exception as exc:  # noqa: BLE001 - reported with what it leaves in place
        logger.exception("App %s is recorded, but a step after that failed", name)
        return AppResult(
            ok=False,
            name=name,
            error=f"recorded {name} v{version}, but could not finish: {exc}",
            record_written=True,
        )
