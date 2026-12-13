"""Explicit, fail-closed migration recovery for historical Crew source patches.

Imported only when the operator invokes the old-install restoration action.
Ordinary native ACP startup, routing and RSI never depend on this module.
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import integration_manager as _manager
from .integration_manager import (
    IntegrationError, _PREFIX, _read_json, _normalized_sha, _crew_seam_is_symlink,
    _snapshot_transaction_path, _restore_transaction_path, _remove_pyc,
)
from ..state_io import _atomic_json_write


def _atomic_copy(src: Path, dst: Path) -> None:
    # Preserve the established injectable atomic-copy seam during migration.
    _manager._atomic_copy(src, dst)


def _is_redirected(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, 'is_junction', lambda: False)())


def _validate_owned_snapshot_path(path: Path, app_home: Path, subdir: str) -> None:
    """Refuse paths outside the correct BYO data root, including redirected parents.

    Legacy integration.json is mutable user data, not authority to read from an
    arbitrary location or delete someone else's saved files.
    """
    owned_root = app_home / 'data' / subdir
    try:
        root_resolved = owned_root.resolve(strict=False)
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise IntegrationError(f'cannot verify owned {subdir} path: {exc}') from exc
    if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
        raise IntegrationError(f'recorded {subdir} path is outside BYO data root; refusing restore')
    current = path
    while True:
        if _is_redirected(current):
            raise IntegrationError(f'recorded {subdir} path is redirected; refusing restore')
        if current == current.parent:
            break
        current = current.parent


def _verify_snapshot_hashes(plans: list[dict[str, Any]]) -> None:
    """Fail before any Crew mutation if a stored backup/snapshot has changed."""
    for plan in plans:
        for key in ('installed', 'pristine'):
            if key not in plan:
                continue
            path = Path(plan[key])
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != plan[key + '_sha256']:
                raise IntegrationError(f'recorded {key} backup changed during restore preflight: {plan["rel"]}')


def _checked_uninstall_seam(crew_package: Path, rel: str) -> Path:
    """Resolve only literal Crew descendants; never trust recorded install JSON paths.

    Recorded paths can outlive upgrades and are read from mutable app data.
    Reject traversal, ambiguous separators, Windows drive syntax and links
    before either comparing or modifying a file.
    """
    if not rel.startswith(_PREFIX):
        raise IntegrationError(f"invalid recorded Crew seam path: {rel}")
    suffix = rel[len(_PREFIX):]
    parts = suffix.split("/")
    if any(part in ("", ".", "..") or ":" in part or "\x00" in part for part in parts):
        raise IntegrationError(f"invalid recorded Crew seam path: {rel}")
    live = crew_package.joinpath(*parts)
    if _crew_seam_is_symlink(crew_package, live):
        raise IntegrationError(f"recorded Crew seam is symlinked or outside Crew: {rel}")
    return live


def _recorded_uninstall_paths(state: dict[str, Any], key: str) -> list[str]:
    """Read an owned-file manifest without silently dropping malformed entries."""
    raw = state.get(key, [])
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise IntegrationError(f"invalid recorded {key} manifest; refusing uninstall")
    return [item.replace("\\", "/") for item in raw]


def _verify_uninstall_precommit(crew_package: Path, plans: list[dict[str, Any]]) -> None:
    """Recheck preflight identities immediately before the first destructive write.

    It is not a cross-process filesystem lock, but it prevents overwriting
    changes made while transaction snapshots were being constructed.
    """
    for plan in plans:
        live = _checked_uninstall_seam(crew_package, plan["rel"])
        if plan.get("missing"):
            if live.exists() or live.is_symlink():
                raise IntegrationError(f"Crew seam appeared during uninstall preflight: {plan['rel']}; retry")
        elif not live.is_file() or hashlib.sha256(live.read_bytes()).hexdigest() != plan["preflight_sha256"]:
            raise IntegrationError(f"Crew seam changed during uninstall preflight: {plan['rel']}; retry")


def _prepare_restore_plans(
    state: dict[str, Any], app_home: Path, crew_package: Path,
    backup_root: Path, runtime_overlay_root: Path,
) -> list[dict[str, Any]]:
    """Verify ownership of every historical Crew seam before any mutation."""
    generated = _recorded_uninstall_paths(state, "generated_files")
    dashboard_assets = _recorded_uninstall_paths(state, "dashboard_assets")
    created = _recorded_uninstall_paths(state, "created_files")
    # A seam must have exactly one cleanup action: conflicting/duplicate metadata
    # must not allow one path to be restored then deleted by another plan.
    all_seams = generated + dashboard_assets + created
    if len(set(all_seams)) != len(all_seams):
        raise IntegrationError("duplicate recorded Crew seam path; refusing ambiguous uninstall")
    plans: list[dict[str, Any]] = []
    for rel in generated + dashboard_assets:
        live = _checked_uninstall_seam(crew_package, rel)
        installed = runtime_overlay_root / rel
        pristine = backup_root / rel[len(_PREFIX):]
        _validate_owned_snapshot_path(installed, app_home, 'integration-runtime')
        _validate_owned_snapshot_path(pristine, app_home, 'backups')
        if not live.is_file() or not installed.is_file() or not pristine.is_file():
            raise IntegrationError(f"cannot prove safe restore for {rel}; required live/snapshot/backup file is missing")
        try:
            if _normalized_sha(live) != _normalized_sha(installed):
                raise IntegrationError(
                    f"refusing to restore {rel}: Crew seam changed after Kiro BYO installed it"
                )
        except OSError as exc:
            raise IntegrationError(f"could not verify {rel}: {exc}") from exc
        plans.append({
            "kind": "restore", "rel": rel, "live": live, "pristine": pristine,
            "preflight_sha256": hashlib.sha256(live.read_bytes()).hexdigest(),
            "installed": installed, "installed_sha256": hashlib.sha256(installed.read_bytes()).hexdigest(),
            "pristine_sha256": hashlib.sha256(pristine.read_bytes()).hexdigest(),
        })

    for rel in created:
        live = _checked_uninstall_seam(crew_package, rel)
        installed = runtime_overlay_root / rel
        if not live.exists():
            plans.append({"kind": "delete", "rel": rel, "live": live, "missing": True})
            continue
        _validate_owned_snapshot_path(installed, app_home, 'integration-runtime')
        if not live.is_file() or not installed.is_file():
            raise IntegrationError(f"cannot prove ownership of Kiro BYO-created seam {rel}")
        try:
            if _normalized_sha(live) != _normalized_sha(installed):
                raise IntegrationError(
                    f"refusing to delete {rel}: file no longer matches the Kiro BYO-installed snapshot"
                )
        except OSError as exc:
            raise IntegrationError(f"could not verify {rel}: {exc}") from exc
        plans.append({
            "kind": "delete", "rel": rel, "live": live, "missing": False,
            "preflight_sha256": hashlib.sha256(live.read_bytes()).hexdigest(),
            "installed": installed, "installed_sha256": hashlib.sha256(installed.read_bytes()).hexdigest(),
        })

    return plans


def uninstall_from_app(app_root: Path, app_home: Path) -> dict[str, Any]:
    """Restore pristine KiroCrew files and remove the Kiro BYO runtime.

    Uninstall is deliberately fail-closed.  Kiro BYO only restores/deletes a
    Crew seam when the live bytes still match the exact runtime snapshot from
    the last successful install.  If another extension or a Crew update changed
    a patched file afterwards, uninstall refuses rather than destroying those
    foreign changes.
    """
    state_path = app_home / "data" / "integration.json"
    if _is_redirected(app_home) or _is_redirected(app_home / 'data') or _is_redirected(state_path):
        raise IntegrationError('BYO recovery data root is redirected; refusing restore')
    state = _read_json(state_path)
    if not state:
        return {
            "ok": True,
            "installed": False,
            "restart_required": False,
            "restored_files": [],
            "removed_files": [],
            "note": "No recorded Kiro BYO integration was installed.",
        }

    crew_package = Path(str(state.get("crew_package") or "")).expanduser()
    site_packages = Path(str(state.get("site_packages") or "")).expanduser()
    crew_version = str(state.get("detected_version") or "").strip()
    backup_root = Path(str(state.get("backup_root") or "")).expanduser()
    runtime_overlay_root = Path(str(state.get("runtime_overlay_root") or "")).expanduser()
    if not crew_package.is_dir() or not site_packages.is_dir() or not crew_version:
        raise IntegrationError("recorded integration target is incomplete; repair/update Kiro BYO integration before uninstalling")
    _validate_owned_snapshot_path(backup_root, app_home, 'backups')
    _validate_owned_snapshot_path(runtime_overlay_root, app_home, 'integration-runtime')
    if not backup_root.is_dir() or not runtime_overlay_root.is_dir():
        raise IntegrationError("pristine backup/runtime snapshot is missing; refusing destructive uninstall")

    plans = _prepare_restore_plans(state, app_home, crew_package, backup_root, runtime_overlay_root)

    runtime = site_packages / "kiro_byo"
    pth = site_packages / "kiro_byo_bootstrap.pth"
    if runtime.is_symlink() or pth.is_symlink():
        raise IntegrationError("installed runtime/bootstrap path is symlinked; refusing uninstall")
    if runtime.exists():
        if not runtime.is_dir():
            raise IntegrationError("site-packages/kiro_byo is not a directory; refusing to remove it")
        bootstrap_path = runtime / "_bootstrap_state.json"
        bootstrap = _read_json(bootstrap_path)
        if not bootstrap:
            raise IntegrationError("installed kiro_byo runtime has no ownership state; refusing to remove it")
        recorded_home = str(bootstrap.get("kiro_byo_home") or "")
        installed_via = str(bootstrap.get("installed_via") or "")
        if not recorded_home or Path(recorded_home).expanduser() != app_home:
            raise IntegrationError("installed kiro_byo runtime belongs to a different app data directory")
        if installed_via != "kirocrew-app":
            raise IntegrationError("installed kiro_byo runtime was not created by the KiroCrew App integration")
    if pth.exists():
        try:
            if pth.read_text(encoding="ascii") != "import kiro_byo.bootstrap_patch\n":
                raise IntegrationError("kiro_byo_bootstrap.pth contains foreign content; refusing to remove it")
        except UnicodeError as exc:
            raise IntegrationError("kiro_byo_bootstrap.pth contains foreign content; refusing to remove it") from exc

    txn_parent = app_home / "data" / "integration-transactions"
    txn_parent.mkdir(parents=True, exist_ok=True)
    restored: list[str] = []
    removed: list[str] = []
    with tempfile.TemporaryDirectory(prefix="kiro-byo-uninstall-", dir=str(txn_parent)) as td:
        txn = Path(td)
        snapshots: list[dict[str, Any]] = []
        for plan in plans:
            live = Path(plan["live"])
            snap = txn / "crew" / plan["rel"][len(_PREFIX):]
            snap.parent.mkdir(parents=True, exist_ok=True)
            snapshots.append({
                "live": live, "snap": snap,
                "existed": _snapshot_transaction_path(live, snap),
            })
        runtime_snap = txn / "runtime"
        runtime_existed = _snapshot_transaction_path(runtime, runtime_snap, directory=True)
        pth_snap = txn / "kiro_byo_bootstrap.pth"
        pth_existed = _snapshot_transaction_path(pth, pth_snap)
        state_snap = txn / "integration.json"
        _snapshot_transaction_path(state_path, state_snap)
        snapshots_by_live = {snap["live"]: snap for snap in snapshots}
        touched_seams: list[dict[str, Any]] = []
        touched_runtime = touched_pth = touched_state = False

        # A process/extension may have changed Crew after initial inspection.
        # Check *before* starting mutation, so a refusal never rolls back over
        # foreign changes or removes a third-party-owned newly created file.
        _verify_uninstall_precommit(crew_package, plans)
        _verify_snapshot_hashes(plans)
        try:
            for plan in plans:
                live = Path(plan["live"])
                if plan["kind"] == "restore":
                    touched_seams.append(snapshots_by_live[live])
                    _atomic_copy(Path(plan["pristine"]), live)
                    _remove_pyc(live)
                    restored.append(plan["rel"])
                elif not plan.get("missing"):
                    touched_seams.append(snapshots_by_live[live])
                    live.unlink(missing_ok=True)
                    _remove_pyc(live)
                    removed.append(plan["rel"])

            if runtime.is_dir():
                touched_runtime = True
                shutil.rmtree(runtime)
            touched_pth = True
            pth.unlink(missing_ok=True)
            touched_state = True
            state_path.unlink(missing_ok=True)

            # Do not delete historical backups or the exact installed runtime
            # snapshot: they are migration evidence and may be needed for audit.
            # The active integration receipt alone is removed after restoration.
            audit_dir = app_home / 'data' / 'integration-recovery-audit'
            if _is_redirected(audit_dir):
                raise IntegrationError('recovery audit directory is redirected')
            audit_path = audit_dir / ('restore-' + uuid.uuid4().hex + '.json')
            _atomic_json_write(audit_path, {
                'schema': 1, 'action': 'legacy_restore',
                'at': datetime.now(timezone.utc).isoformat(),
                'crew_version': crew_version,
                'restored_files': list(restored), 'removed_files': list(removed),
                'verified_sha256': {
                    plan['rel']: {key: plan[key] for key in
                                  ('preflight_sha256', 'installed_sha256', 'pristine_sha256')
                                  if key in plan}
                    for plan in plans
                },
                'backups_preserved': True, 'installed_snapshot_preserved': True,
                'user_data_preserved': True,
            })
        except Exception as exc:
            rollback_errors: list[str] = []
            for snap in reversed(touched_seams):
                try:
                    _restore_transaction_path(snap["live"], snap["snap"], snap["existed"])
                    _remove_pyc(snap["live"])
                except OSError as rollback_exc:
                    rollback_errors.append(str(rollback_exc))
            for changed, label, dst, snap, existed, directory in (
                (touched_runtime, "runtime package", runtime, runtime_snap, runtime_existed, True),
                (touched_pth, "bootstrap pth", pth, pth_snap, pth_existed, False),
                (touched_state, "integration state", state_path, state_snap, True, False),
            ):
                if changed:
                    try:
                        _restore_transaction_path(dst, snap, existed, directory=directory)
                    except OSError as rollback_exc:
                        rollback_errors.append(f"{label}: {rollback_exc}")
            suffix = "; rollback issues: " + "; ".join(rollback_errors) if rollback_errors else ""
            if isinstance(exc, IntegrationError):
                raise IntegrationError(str(exc) + suffix) from exc
            raise IntegrationError(f"integration uninstall failed: {exc}{suffix}") from exc

    return {
        "ok": True,
        "installed": False,
        "restart_required": True,
        "crew_version": crew_version,
        "restored_files": restored,
        "removed_files": removed,
    }
