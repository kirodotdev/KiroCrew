"""Bring the record of an app whose folder is a git checkout up to the files in it.

An update swaps the app's files, which would retire a checkout's ``.git`` with them, so
``git_checkout_obstruction`` refuses it. After the owner pulls a new version into the
checkout, ``installed.json`` still names the old one. ``update_app(in_place=True)`` runs
the checks a folder update runs on the manifest already in the folder, then writes only
what the gateway keeps about the app: the approved set, the owner's disable, the startup
approval, the UI scripts copy and the record. No file of the folder is moved, copied or
deleted, so ``.git``, ``data/`` and ``.app_secret`` stay as they are.

The manifest the owner approved is not in the folder after a pull, so the checks compare with
no baseline: whatever the pulled manifest asks for at once is asked about, a grant
outside the stored approved set is held back, and session control leaves the app off
until it is enabled again.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.apps import checked_manifest, protected_app_state, protected_app_ui
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    AppResult,
    _approved_grants_snapshot,
    _pin,
    _pinned_app_dir,
    _restore_approved_grants,
    _write_approved_grants,
    _write_installed,
    gateway_data_dir_obstruction,
    git_checkout_obstruction,
    hold_app_record_lock,
    holds_app_record_locks,
)
from kiro_crew.apps.tree_sync import sync_record, sync_tree
from kiro_crew.atomic_write import fsync_dir
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.sel import sel
from kiro_crew.user_json import loads_user_json

if TYPE_CHECKING:
    from kiro_crew.apps.manager import InstalledApp
    from kiro_crew.apps.manifest import AppManifest

#: The code of an in-place update of a folder that is not a git checkout.
NOT_A_CHECKOUT_CODE = "app_update_not_a_checkout"


def _refused(name: str, operation: str, error: str, code: str = "") -> AppResult:
    sel().log_api_access(
        caller="app_update",
        operation=operation,
        outcome="rejected",
        resources=f"name={name!r}",
        error=error,
    )
    return AppResult(ok=False, name=name, error=error, error_code=code)


def refusal(name: str, source: Path, dest: Path) -> AppResult | None:
    """Why *source* cannot be updated in place as the app *name* at *dest*, or ``None``."""
    from kiro_crew.apps.execution import shipped_builtin_app_root

    if is_link_or_junction(dest) or source != _pinned_app_dir(name):
        return _refused(
            name,
            "in_place",
            f"an in-place update reads the app's own folder {dest}, not {source}",
            NOT_A_CHECKOUT_CODE,
        )
    if not git_checkout_obstruction(dest):
        return _refused(name, "in_place", not_a_checkout(dest), NOT_A_CHECKOUT_CODE)
    if shipped_builtin_app_root(name) is not None:
        return _refused(name, "in_place", f"{name!r} must register from its shipped copy")
    saved = dest.parent / f".{name}-data-tmp"
    if os.path.lexists(saved):
        return _refused(name, "in_place", f"recover the app data at {saved} before updating")
    return None


def not_a_checkout(dest: Path) -> str:
    """The refusal of an in-place update of the app folder *dest*, which has no ``.git``."""
    return (
        f"the app's folder {dest} is not a git checkout, so there is nothing to update "
        "in place. Nothing was changed. Update it without --in-place."
    )


def _cron_file_refusal(
    name: str, manifest: AppManifest, manifest_bytes: bytes, enabled: bool
) -> str | None:
    from kiro_crew.apps.bridges import _app_crons_path, _cron_defs_from_manifest
    from kiro_crew.member_records import _read_regular_no_follow

    # The parser drops malformed entries. Retiring scheduler jobs needs the complete list.
    entries = loads_user_json(manifest_bytes.decode("utf-8")).get("crons", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        return f"{APP_MANIFEST_FILENAME} must declare crons as a list of objects"
    path = _app_crons_path(name)
    expected, _ = _cron_defs_from_manifest(name, manifest)
    if not os.path.lexists(path):
        # Disabling removes the file, and enabling writes it from the manifest.
        if not expected or not enabled:
            return None
    else:
        try:
            contents = _read_regular_no_follow(path)
            if contents is not None and json.loads(contents.decode("utf-8")) == expected:
                return None
        except (OSError, ValueError) as exc:
            return f"could not read the checkout's cron definitions at {path}: {exc}"
    return (
        f"the update would change {path}. Reconcile its cron definitions before updating in place"
    )


@holds_app_record_locks
def write_record(
    name: str,
    dest: Path,
    meta: InstalledApp,
    existing: InstalledApp,
    approved_grants: dict[str, list[str]],
    manifest: AppManifest,
    manifest_bytes: bytes,
) -> tuple[AppResult | None, str | None]:
    """Write *meta* and what goes with it, or put every one of them back.

    Returns the refusal or failure (``None`` when written) and the startup approval
    that stood before, for the update's notice.
    """
    hold_app_record_lock(name)
    obstruction = gateway_data_dir_obstruction(dest) or _cron_file_refusal(
        name, manifest, manifest_bytes, meta.enabled
    )
    if obstruction:
        return _refused(name, "in_place", obstruction), None
    try:
        prior_grants = _approved_grants_snapshot(name)
        prior_startup = protected_app_state.read_startup_text(name)
    except (OSError, ValueError) as exc:
        error = f"could not read the approved permissions or startup approval of {name!r}: {exc}"
        return AppResult(ok=False, name=name, error=error), None
    prior_disabled = protected_app_state.owner_disabled(name)
    try:
        pin = _pin(_pinned_app_dir(name))
    except OSError as exc:
        return _refused(name, "in_place", str(exc), NOT_A_CHECKOUT_CODE), None

    previous_ui: Path | None = None
    ui_copy = protected_app_ui.copy_root(name)
    grants_file = protected_app_state.grants_path(name)
    undo: list[Callable[[], None]] = []
    record_written: list[bool] = []
    with closing(pin):

        def restore_ui() -> None:
            protected_app_ui.restore(name, previous_ui)
            if previous_ui is None and os.path.lexists(ui_copy):
                raise OSError(f"could not remove the uncommitted UI copy at {ui_copy}")
            fsync_dir(ui_copy.parent)

        def restore_grants() -> None:
            _restore_approved_grants(name, prior_grants)
            if prior_grants is None:
                fsync_dir(grants_file.parent)
            else:
                sync_record(grants_file)

        try:
            if not prior_disabled:
                protected_app_state.set_owner_disabled(name, True)
            pin.verify()
            previous_ui = protected_app_ui.record(name, dest / "ui", dest)
            undo.append(restore_ui)
            sync_tree(ui_copy)
            fsync_dir(ui_copy.parent.parent)
            undo.append(restore_grants)
            _write_approved_grants(name, approved_grants)
            sync_record(grants_file)
            if not manifest.ui.startup and prior_startup is not None:
                undo.append(
                    partial(
                        protected_app_state.write_startup_text, name, prior_startup, synced=True
                    )
                )
                protected_app_state.write_startup_text(name, None)
            pin.verify()
            if checked_manifest.read_bytes(dest / APP_MANIFEST_FILENAME) != manifest_bytes:
                raise ValueError(
                    f"{APP_MANIFEST_FILENAME} changed during the update. Retry with the new manifest"
                )
            _write_installed(
                name, meta, synced=True, on_written=lambda: record_written.append(True)
            )
            if not prior_disabled and (meta.enabled or not existing.enabled):
                protected_app_state.set_owner_disabled(name, False)
        except (OSError, ValueError) as exc:
            errors = []
            if record_written:
                try:
                    pin.verify()
                    _write_installed(name, existing, synced=True)
                except (OSError, ValueError) as rollback_exc:
                    errors.append(str(rollback_exc))
            for restore in reversed(undo):
                try:
                    restore()
                except (OSError, ValueError) as rollback_exc:
                    errors.append(str(rollback_exc))
            if not errors and not prior_disabled:
                try:
                    protected_app_state.set_owner_disabled(name, False)
                except (OSError, ValueError) as rollback_exc:
                    errors.append(str(rollback_exc))
            rollback = f"; rollback failed: {', '.join(errors)}" if errors else ""
            return (
                AppResult(
                    ok=False, name=name, error=f"failed to update the app record: {exc}{rollback}"
                ),
                None,
            )
    protected_app_ui.discard(previous_ui)
    return None, prior_startup
