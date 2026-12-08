"""Pause the cron jobs that run scripts a restore changes under ``crons/``.

Split from :mod:`kiro_crew.snapshot`, which imports every name here back, so callers
and patches keep using ``kiro_crew.snapshot``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.snapshot_archive import _safe_name, _terminal_safe
from kiro_crew.snapshot_components import _is_host_local


def _cron_scripts_restored(snap: Path, mc: Path, mode: str) -> list[str]:
    """The ``crons/``-relative files this restore installs, changes, or removes.

    Replace also counts live-only files it removes; merge counts only new bundle files.
    """
    root = snap / "crons"
    if not root.is_dir() or platform_compat.is_link_or_junction(root):
        return []
    changed: list[str] = []
    for src in sorted(root.rglob("*")):
        rel = src.relative_to(root)
        if not src.is_file() or src.is_symlink() or _is_host_local(("crons", *rel.parts)):
            continue
        live = mc / "crons" / rel
        if not os.path.lexists(live):
            changed.append(rel.as_posix())
        elif mode == "replace" and (
            not live.is_file() or live.is_symlink() or live.read_bytes() != src.read_bytes()
        ):
            changed.append(rel.as_posix())
    live_root = mc / "crons"
    if mode == "replace" and not platform_compat.is_link_or_junction(live_root):
        for live in sorted(live_root.rglob("*")):
            rel = live.relative_to(live_root)
            if (
                live.is_file()
                and not live.is_symlink()
                and not _is_host_local(("crons", *rel.parts))
                and not (root / rel).is_file()
            ):
                changed.append(rel.as_posix())
    return changed


def _pause_jobs_on_restored_scripts(mc: Path, held: dict[str, list[str]]) -> None:
    """Pause enabled script and command jobs whenever this restore changes crons/.

    An app's script-only job is exempt when its script is outside crons/
    (:func:`_script_outside_crons`): it runs from the app's bundle. Run before the
    first live write, refusing the restore if the live store cannot be read or paused.
    A replace that swaps in the bundle's crons.json skips this: no live job survives it.
    """
    if not held["script_files"] or held["live_store_replaced"]:
        # The bundle's own command and script jobs are already restored paused.
        return
    # Imported here: the cron service is not on the snapshot module's load path.
    from kiro_crew.cron import CronService, CronStoreBusy, CronStoreUnreadable

    try:
        svc = CronService(base_dir=mc)
        # A store that does not parse loads as empty rather than raising.
        svc.raise_if_store_unreadable()
        jobs = svc.list_jobs(include_disabled=False)
    except (CronStoreBusy, CronStoreUnreadable, OSError):
        held["script_pause_failed"] = ["(the cron store could not be read)"]
        return
    for job in jobs:
        if not (job.command or job.script):
            continue
        if (
            job.script
            and not job.command
            and str(job.created_by or "").startswith("app:")
            and _script_outside_crons(job.script, mc)
        ):
            continue
        _pause_one(svc, job, held)


def _script_outside_crons(spec: str, mc: Path) -> bool:
    """Whether *spec* names an absolute script path outside ``mc/crons``.

    Both the path as stored and the file it resolves to must be outside: a link
    under ``crons/`` is replaced by the restore whatever it points at. A relative
    spec resolves against the running process's directory, and a spec that cannot
    be read or resolved, a missing bundle script included, is unknown, so neither
    is taken as outside.
    Inside is decided by file identity as well as by spelling, so on a
    case-insensitive file system a ``Crons/`` spelling is inside too.
    """
    # Through the facade, so a patch of it reaches this caller too.
    from kiro_crew.cron_script import _data_home_spec, _split_script_spec

    try:
        module = os.path.expanduser(_data_home_spec(_split_script_spec(spec)[0]))
        if not os.path.isabs(module):
            return False
        crons = mc / "crons"
        # Strict: a non-strict resolve swallows a permission error and returns a
        # path that may never reach the link into crons/.
        stored, target = Path(os.path.abspath(module)), Path(module).resolve(strict=True)
        return not (
            _within(stored, Path(os.path.abspath(crons))) or _within(target, crons.resolve())
        )
    except (ValueError, OSError, RuntimeError):
        return False


def _within(path: Path, root: Path) -> bool:
    """Whether *path* is *root* or below it, by spelling or by file identity."""
    from kiro_crew.platform_compat import strip_extended_length_prefix as plain

    if plain(path).is_relative_to(plain(root)):
        return True
    if not os.path.lexists(root):
        return False
    return any(os.path.lexists(p) and os.path.samefile(p, root) for p in (path, *path.parents))


def _pause_one(svc: Any, job: Any, held: dict[str, list[str]]) -> None:
    """Pause one job through the store's locked pause, and list it as paused or failed."""
    from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable

    try:
        paused = svc.enable_job(job.id, enabled=False)
    except (CronStoreBusy, CronStoreUnreadable, OSError):
        paused = False
    held["script_paused" if paused else "script_pause_failed"].append(job.name)


def _report_script_pauses(held: dict[str, list[str]]) -> None:
    """Name the jobs `_pause_jobs_on_restored_scripts` paused, or failed to.

    Called by :func:`_report_held_back`, and by any refusal after the pause, so a
    restore never ends with jobs paused that it did not name.
    """
    if held.get("script_paused"):
        print(
            "⏸  PAUSED: these cron jobs run a script or command, and this restore changed crons/:"
        )
        for name in held["script_paused"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print(
            "   Check each script in crons/, then resume the job on the dashboard's "
            "Schedules page."
        )
    if held.get("script_pause_failed"):
        print(
            "⚠  NOT paused: these cron jobs run a script or command, and this restore "
            "changed crons/, but pausing them failed:"
        )
        for name in held["script_pause_failed"]:
            print(f"     {_safe_name(_terminal_safe(name))}")
        print("   Pause them with `kirocrew cron pause <id>` before restarting the gateway.")
    # Printed once: a refusal and the final summary both call this.
    held["script_paused"], held["script_pause_failed"] = [], []
