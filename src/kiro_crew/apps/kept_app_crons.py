"""The id, owner's pause, kind and run generation of each app cron job a disable removed.

Disabling an app removes every cron job it declares, and the next enable builds them
again from ``app.json``. Without a record each job would come back under a new id and
with the manifest's ``enabled``, so a job the owner paused would run again. The disable
adds each removed manifest job here (:func:`remember`), beside the entries an earlier
enable could not use yet, and the enable reads them back (:func:`read`) so it rebuilds
the same job in the same state; an entry whose kind (``hook``) changed is a new job.
An uninstall drops the record (:func:`forget`), and the record names the install that
wrote it (the install record's ``installedAt``), so one an uninstall could not remove
is no later install's.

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


def _installed_at(app_name: str) -> str:
    from kiro_crew.apps.app_turn_transcripts import _installed_at

    return _installed_at(app_name)


def _entry(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    job_id, hook, generation = entry.get("id"), entry.get("hook", ""), entry.get("generation", 0)
    if not isinstance(job_id, str) or not isinstance(hook, str):
        return None
    if type(generation) is not int or generation < 0:
        return None
    return {
        "id": job_id,
        "paused": entry.get("paused") is True,
        "hook": hook,
        "generation": generation,
    }


def read(app_name: str) -> dict[str, dict[str, Any]] | None:
    """``{job name: {"id", "paused", "hook", "generation"}}`` as the last disable left them.

    ``{}`` when there is no record, or the record is another install's. ``None`` when
    it cannot be read or is not one :func:`remember` writes: the caller then leaves
    the record and the jobs it may hold alone, rather than build them as new.
    """
    try:
        data = json.loads(_path(app_name).read_text(encoding="utf-8"))
        installed_at = _installed_at(app_name)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("could not read the kept cron jobs of %s", app_name, exc_info=True)
        return None
    jobs = data.get("jobs") if isinstance(data, dict) else None
    entries = {n: _entry(e) for n, e in jobs.items()} if isinstance(jobs, dict) else None
    if entries is None or not all(isinstance(n, str) and e for n, e in entries.items()):
        logger.warning("the kept cron jobs of %s are not a record this build writes", app_name)
        return None
    if data.get("installedAt", "") != installed_at:
        return {}
    return {n: e for n, e in entries.items() if e}


def remember(app_name: str, jobs: Mapping[str, Mapping[str, Any]]) -> None:
    """Replace *app_name*'s record with *jobs* (see :func:`read`), for its current install.

    Raises ``OSError``/``ValueError`` when the record cannot be written.
    """
    path = _path(app_name)
    body = {
        n: {
            "id": str(j["id"]),
            "paused": j.get("paused") is True,
            "hook": str(j.get("hook") or ""),
            "generation": int(j.get("generation") or 0),
        }
        for n, j in jobs.items()
    }
    record = {"installedAt": _installed_at(app_name), "jobs": body}
    mkdirs_owner_only(path.parent)
    atomic_write(path, json.dumps(record, sort_keys=True) + "\n")


def forget(app_name: str) -> None:
    """Drop *app_name*'s record (an uninstall, or nothing left to rebuild)."""
    _path(app_name).unlink(missing_ok=True)
