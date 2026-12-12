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

#: Stands in the failed-pause list for "the cron store could not be read": a reason,
#: never printed as a job name (:func:`_report_script_pauses`).
_STORE_UNREADABLE = "\0store-unreadable"


def _restore_changes_cron_scripts(snap: Path, mc: Path, mode: str) -> bool:
    """Whether this restore installs, changes, or removes a file under ``crons/``.

    Replace also counts live-only files it removes; merge counts only new bundle files.
    """
    root = snap / "crons"
    if not root.is_dir() or platform_compat.is_link_or_junction(root):
        return False
    for src in sorted(root.rglob("*")):
        rel = src.relative_to(root)
        if not src.is_file() or src.is_symlink() or _is_host_local(("crons", *rel.parts)):
            continue
        live = mc / "crons" / rel
        if not os.path.lexists(live):
            return True
        if mode == "replace" and (
            not live.is_file() or live.is_symlink() or live.read_bytes() != src.read_bytes()
        ):
            return True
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
                return True
    return False


def _pause_jobs_on_restored_scripts(mc: Path, held: dict[str, list[str]]) -> None:
    """Pause enabled script and command jobs; called when this restore changes crons/.

    An app's script-only job is exempt when its script is in that app's own folder
    (:func:`_runs_its_own_app_script`). Run before the first live write, refusing the
    restore if the live store cannot be read or paused. A replace that swaps in the
    bundle's crons.json skips this: no live job survives it.
    """
    if held["live_store_replaced"]:
        # The bundle's own command and script jobs are already restored paused.
        return
    # Imported here: the cron service is not on the snapshot module's load path.
    from kiro_crew.cron import CronService, CronStoreBusy, CronStoreUnreadable
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    try:
        svc = CronService(base_dir=mc)
        # A store that does not parse loads as empty rather than raising.
        svc.raise_if_store_unreadable()
        jobs = svc.list_jobs(include_disabled=False)
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        held["script_pause_failed"] = [_STORE_UNREADABLE]
        return
    for job in jobs:
        if not (job.command or job.script) or _runs_its_own_app_script(job, mc):
            continue
        _pause_one(svc, job, held)


def _hold_home_for_script_restore(mc: Path) -> Any:
    """Take *mc*'s gateway instance lock, or ``None`` when a gateway holds it.

    Held by the caller through the install, so no gateway can start and claim a run
    before the restored scripts are in place and their jobs paused. Any failure to take
    the lock reads as held.
    """
    from kiro_crew.gateway_lock import GatewayLock, GatewayLockError

    try:
        return GatewayLock(mc).acquire()
    except (GatewayLockError, OSError):
        return None


def _runs_its_own_app_script(job: Any, mc: Path) -> bool:
    """Whether *job* is an app's script-only job whose script is in that app's folder.

    Both the script's folder and the file it resolves to must be inside the app's
    folder and outside ``mc/crons``, resolved strictly: a link from ``crons/`` into the
    app, from the app into ``crons/``, or an app folder that is itself a link into
    ``crons/``, runs a file the restore can replace. A relative spec, a missing file,
    or anything that cannot be resolved is not exempt.
    """
    # Imported here: neither the apps package nor the cron service is on the snapshot
    # module's load path.
    from kiro_crew.apps.bridges import _app_resource_root
    from kiro_crew.cron_script import _data_home_spec, _split_script_spec

    owner = str(job.created_by or "")
    if job.command or not job.script or not owner.startswith("app:"):
        return False
    try:
        root = _app_resource_root(owner.removeprefix("app:")).resolve(strict=True)
        module = Path(os.path.expanduser(_data_home_spec(_split_script_spec(job.script)[0])))
        if not module.is_absolute():
            return False
        # Strict: a non-strict resolve swallows a permission error and returns a path
        # that may never reach the link it should have followed.
        folder = module.parent.resolve(strict=True)
        target = module.resolve(strict=True)
        crons = mc / "crons"
        # A crons/ that is absent holds nothing the restore replaces. One that exists
        # but cannot be resolved (a broken or looping link) is unknown, so not exempt.
        crons = crons.resolve(strict=True) if os.path.lexists(crons) else crons.resolve()
        return all(p.is_relative_to(root) and not p.is_relative_to(crons) for p in (folder, target))
    except (ValueError, OSError, RuntimeError):
        return False


def _pause_one(svc: Any, job: Any, held: dict[str, list[str]]) -> None:
    """Pause one job through the store's locked pause, and list it as paused or failed."""
    from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    try:
        paused = svc.enable_job(job.id, enabled=False)
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        paused = False
    held["script_paused" if paused else "script_pause_failed"].append(job.name)
    if paused:
        held.setdefault("script_paused_ids", []).append(job.id)


def _undo_pauses(mc: Path, held: dict[str, list[str]]) -> None:
    """Switch back on the jobs this restore paused, for a restore that then refuses.

    A job that cannot be switched back on stays listed as paused, so it is still named.
    """
    from kiro_crew.cron import CronService, CronStoreBusy, CronStoreUnreadable
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    still: list[str] = []
    for job_id, name in zip(held.get("script_paused_ids", []), held["script_paused"]):
        try:
            resumed = CronService(base_dir=mc).enable_job(job_id, enabled=True)
        except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
            resumed = False
        if not resumed:
            still.append(name)
    held["script_paused"], held["script_paused_ids"] = still, []


def _still_paused(mc: Path, names: list[str]) -> list[str]:
    """The *names* whose job the live store has switched off, all of them if unreadable."""
    from kiro_crew.cron import CronService, CronStoreBusy, CronStoreUnreadable
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    try:
        svc = CronService(base_dir=mc)
        svc.raise_if_store_unreadable()
        off = {j.name for j in svc.list_jobs(include_disabled=True) if not j.enabled}
    except (CronStoreBusy, CronStoreUnreadable, CronStoreMigrationError, OSError):
        return names
    return [name for name in names if name in off]


def _report_script_pauses(held: dict[str, list[str]], mc: Path) -> None:
    """Name the jobs `_pause_jobs_on_restored_scripts` paused, or failed to.

    Called once the install returns or raises, however it ends, so a restore never
    ends with jobs paused that it did not name. A paused job is named only while the
    live store still has it paused: a replace that rolls back puts the store back as
    it was before the pause.
    """
    if held.get("script_paused"):
        held["script_paused"] = _still_paused(mc, held["script_paused"])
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
    # A failed pause always refuses the install (``ScriptJobPauseFailed``), so these
    # lines only ever follow a restore that wrote nothing.
    failed = held.get("script_pause_failed") or []
    if _STORE_UNREADABLE in failed:
        print(
            "⚠  The restore stopped before writing anything: the cron store could not "
            "be read, so the jobs that run these scripts could not be paused."
        )
    names = [name for name in failed if name != _STORE_UNREADABLE]
    if names:
        print(
            "⚠  The restore stopped before writing anything: these cron jobs run a "
            "script or command, and pausing them failed:"
        )
        for name in names:
            print(f"     {_safe_name(_terminal_safe(name))}")
    if failed:
        unchanged = "crons/ and cron jobs are" if not held.get("script_paused") else "crons/ is"
        print(
            f"   Your {unchanged} unchanged. Restore again once the cron store "
            "can be read and written."
        )
    # Printed once: a refusal and the final summary both call this.
    held["script_paused"], held["script_pause_failed"] = [], []
