"""CLI commands for Kiro Crew cloud backup and restore.

The ``kirocrew backup`` command performs backup and restore operations against a local
filesystem target (Phase 1) or Kiro Files (Phase 2). It backs up real component data
from the data home and restores it through the crash-safe journal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_main(args: argparse.Namespace) -> int:
    """Run a backup to the configured target (or dry-run to show what would be backed up)."""
    from kiro_crew.backup_components import backup_components, is_never_shipped
    from kiro_crew.backup_identity import memory_identity, tree_identity

    home = Path(args.home) if args.home else _default_home()
    if not home.is_dir():
        print(f"Error: data home does not exist: {home}", file=sys.stderr)
        return 1

    # Dry run: list components
    if getattr(args, "dry_run", False):
        components = backup_components()
        print(f"Data home: {home}")
        print(f"Found {len(components)} component(s):")
        for name, comp in components.items():
            paths_str = ", ".join(comp.paths) if comp.paths else "(not confirmed)"
            print(f"  {name}: {paths_str} [{comp.kind}]")
        return 0

    # Phase 1: require --fake to use local filesystem storage
    if not getattr(args, "fake", None):
        print("Error: --fake <path> required (real target in Phase 2)", file=sys.stderr)
        print("Use --dry-run to see what would be backed up", file=sys.stderr)
        return 1

    storage = Path(args.fake)
    storage.mkdir(parents=True, exist_ok=True)

    # Generate run identity
    install_id = f"cli-{uuid.uuid4().hex[:8]}"
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    print(f"Backup install: {install_id}")
    print(f"Backup run: {run_id}")

    # Create run directory in storage
    run_dir = storage / run_id
    run_dir.mkdir(exist_ok=True)

    # Collect components and back up real data
    components = backup_components()
    print(f"\nBacking up {len(components)} component(s)...")

    manifest_files: dict[str, dict[str, Any]] = {}
    component_hashes: dict[str, str] = {}
    total_files = 0
    total_bytes = 0

    for name, comp in components.items():
        if not comp.paths:
            continue  # Skip unconfirmed components

        comp_files: list[dict[str, Any]] = []
        for rel_path in comp.paths:
            full_path = home / rel_path
            if not full_path.exists():
                continue

            if full_path.is_dir():
                # Back up directory tree
                tree_hash = tree_identity(full_path)
                component_hashes[f"{name}:{rel_path}"] = tree_hash

                for root, _dirs, files in os.walk(full_path):
                    root_path = Path(root)
                    for filename in files:
                        src = root_path / filename
                        rel = src.relative_to(home)
                        if is_never_shipped(str(rel)):
                            continue
                        # Copy file to storage
                        dest = run_dir / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dest)
                        file_hash = _sha256_file(src)
                        comp_files.append(
                            {"path": str(rel), "sha256": file_hash, "size": src.stat().st_size}
                        )
                        total_files += 1
                        total_bytes += src.stat().st_size
            else:
                # Back up single file
                rel = full_path.relative_to(home)
                if is_never_shipped(str(rel)):
                    continue
                dest = run_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(full_path, dest)
                file_hash = _sha256_file(full_path)
                comp_files.append(
                    {"path": str(rel), "sha256": file_hash, "size": full_path.stat().st_size}
                )
                total_files += 1
                total_bytes += full_path.stat().st_size

        if comp_files:
            manifest_files[name] = {"files": comp_files, "kind": comp.kind}
            print(f"  {name}: {len(comp_files)} file(s)")

    # Compute memory identity if memory DB exists
    memory_db = home / "memory.db"
    if memory_db.exists():
        try:
            import sqlite3

            conn = sqlite3.connect(memory_db)
            conn.row_factory = sqlite3.Row
            rows = [dict(r) for r in conn.execute("SELECT * FROM memories").fetchall()]
            conn.close()
            if rows:
                mem_hash = memory_identity(rows)
                component_hashes["memory:db"] = mem_hash
                print(f"  memory identity: {mem_hash[:16]}...")
        except Exception:
            pass  # Memory DB may not exist or be empty

    # Create manifest
    manifest: dict[str, Any] = {
        "format": "kirocrew-backup/3",
        "installId": install_id,
        "runId": run_id,
        "components": manifest_files,
        "hashes": component_hashes,
        "stats": {"files": total_files, "bytes": total_bytes},
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True, indent=2).encode()
    manifest_sha = _sha256(manifest_bytes)

    # Write manifest
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_bytes(manifest_bytes)

    # Write state file for restore to find
    state_file = storage / "backup-state.json"
    state_file.write_text(
        json.dumps(
            {
                "installId": install_id,
                "runId": run_id,
                "manifestSha256": manifest_sha,
            },
            indent=2,
        )
    )

    print(f"\nBackup complete: {total_files} file(s), {total_bytes:,} bytes")
    print(f"  Run directory: {run_dir}")
    return 0


def restore_main(args: argparse.Namespace) -> int:
    """Restore from a backup target to this data home."""
    from kiro_crew.restore_journal import RestoreJournal, apply_file, preflight_manifest

    home = Path(args.home) if args.home else _default_home()

    # Phase 1: require --fake for now
    if not getattr(args, "fake", None):
        print("Error: --fake <path> required (real target in Phase 2)", file=sys.stderr)
        return 1

    storage = Path(args.fake)
    if not storage.is_dir():
        print(f"Error: fake storage does not exist: {storage}", file=sys.stderr)
        return 1

    # Read the backup state from storage
    state_file = storage / "backup-state.json"
    if not state_file.exists():
        print(f"Error: no backup found in {storage}", file=sys.stderr)
        print("Run 'kirocrew backup run --fake <path>' first", file=sys.stderr)
        return 1

    state = json.loads(state_file.read_text())
    manifest_sha = state["manifestSha256"]
    run_id = state["runId"]
    print(f"Found backup: run={run_id}")

    # Read the manifest
    run_dir = storage / run_id
    manifest_file = run_dir / "manifest.json"
    if not manifest_file.exists():
        print(f"Error: manifest not found in {run_dir}", file=sys.stderr)
        return 1

    manifest = json.loads(manifest_file.read_text())
    print(f"Manifest sha256: {manifest_sha[:16]}...")

    # Collect all files to restore
    files_to_restore: list[str] = []
    for comp_name, comp_data in manifest.get("components", {}).items():
        for file_info in comp_data.get("files", []):
            files_to_restore.append(file_info["path"])

    if not files_to_restore:
        print("No files to restore in this backup.")
        return 0

    print(f"\nFiles to restore: {len(files_to_restore)}")

    # Preflight the manifest to validate paths
    print("Preflighting manifest...")
    preflight_manifest(files_to_restore)
    print(f"  {len(files_to_restore)} path(s) passed preflight")

    # Create data home if needed
    home.mkdir(parents=True, exist_ok=True)

    # Create and begin the restore journal
    journal = RestoreJournal(home)
    print(f"\nRestore target: {home}")
    print(f"Journal file: {journal._path}")

    # Begin the restore (takes exclusive lock, loads/creates journal)
    restore_run_id = f"restore-{uuid.uuid4().hex[:8]}"
    print(f"Beginning restore run: {restore_run_id}")
    journal.begin(restore_run_id, manifest_sha, files_to_restore)

    restored_count = 0
    skipped_count = 0
    restored_bytes = 0

    try:
        # Restore each file through the journal
        for comp_name, comp_data in manifest.get("components", {}).items():
            for file_info in comp_data.get("files", []):
                rel_path = file_info["path"]
                src_file = run_dir / rel_path

                if not src_file.exists():
                    print(f"  Warning: {rel_path} not in backup", file=sys.stderr)
                    continue

                # Read the backed-up file
                data = src_file.read_bytes()

                # Apply through the journal (crash-safe write)
                applied = apply_file(journal, home, rel_path, data)
                if applied:
                    restored_count += 1
                    restored_bytes += len(data)
                else:
                    skipped_count += 1  # Already applied

        # Mark the restore complete (releases lock)
        journal.mark_complete()
        print(f"\nRestore complete: {restored_count} file(s), {restored_bytes:,} bytes")
        if skipped_count:
            print(f"  ({skipped_count} file(s) already present)")

    except BaseException:
        journal.cancel()
        raise

    return 0


def _default_home() -> Path:
    """The default data home from the environment or platform default."""
    import os

    env_home = os.environ.get("KIRO_CREW_HOME")
    if env_home:
        return Path(env_home)
    # Fall back to platform default
    from kiro_crew.config import config_dir

    return config_dir()


def register_backup_parser(sub: _Commands) -> None:
    """Register the backup command group."""
    p = sub.add_parser(
        "backup",
        help="Cloud backup operations",
        description="Back up this Kiro Crew data home to cloud storage.",
    )
    backup_sub = p.add_subparsers(dest="backup_command", metavar="<subcommand>")

    # backup run (the default action)
    run_p = backup_sub.add_parser("run", help="Run a backup")
    run_p.add_argument("--fake", metavar="PATH", help="Use fakefiles target at PATH")
    run_p.add_argument("--home", metavar="PATH", help="Data home to back up")
    run_p.add_argument("--dry-run", action="store_true", help="List what would be backed up")

    # backup restore
    restore_p = backup_sub.add_parser("restore", help="Restore from a backup")
    restore_p.add_argument("--fake", metavar="PATH", help="Use fakefiles target at PATH")
    restore_p.add_argument("--home", metavar="PATH", help="Data home to restore to")

    # backup status (placeholder for Phase 2)
    backup_sub.add_parser("status", help="Show backup status")
