"""The id and the owner's pause of each app cron job a disable removed.

Disabling an app removes every cron job it declares, and the next enable builds them
again from ``app.json``. Without a record each job would come back under a new id and
with the manifest's ``enabled``, so a job the owner paused would run again. The disable
writes each manifest job's id and pause here (:func:`remember`), and the enable reads
them back (:func:`read`) so it rebuilds the same job in the same state. An uninstall
drops the record (:func:`forget`), so a new install starts from the manifest.

The record is ``member-records/app-crons-kept/<app>.json``, beside the other records an
app's own code must not write (:mod:`kiro_crew.apps.protected_app_state`). Only the
gateway's disable and enable touch it, so it stays off the servers' start path.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kiro_crew.apps import protected_app_state
from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

#: The record's directory under ``member-records/``.
KIND = "app-crons-kept"


def _path(app_name: str) -> Path:
    return protected_app_state._record_path(KIND, app_name, ".json")


def read(app_name: str) -> dict[str, dict[str, Any]]:
    """``{job name: {"id": str, "paused": bool}}`` as the last disable left them.

    An unreadable record reads as empty: the jobs come back as the manifest says.
    """
    try:
        data = json.loads(_path(app_name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("could not read the kept cron jobs of %s", app_name, exc_info=True)
        return {}
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, dict):
        return {}
    return {
        name: {"id": entry["id"], "paused": entry.get("paused") is True}
        for name, entry in jobs.items()
        if isinstance(name, str) and isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }


def remember(app_name: str, jobs: Mapping[str, Mapping[str, Any]]) -> None:
    """Replace *app_name*'s record with *jobs* (see :func:`read`).

    Raises ``OSError``/``ValueError`` when the record cannot be written.
    """
    path = _path(app_name)
    mkdirs_owner_only(path.parent)
    body = {n: {"id": str(j["id"]), "paused": j.get("paused") is True} for n, j in jobs.items()}
    atomic_write(path, json.dumps({"jobs": body}, sort_keys=True) + "\n")


def forget(app_name: str) -> None:
    """Drop *app_name*'s record (an uninstall)."""
    _path(app_name).unlink(missing_ok=True)
