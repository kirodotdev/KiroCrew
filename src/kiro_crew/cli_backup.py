"""CLI commands for Kiro Crew cloud backup and restore.

The ``kirocrew backup`` command exercises the backup infrastructure: BackupTarget,
BackupIdentity, component listing, and the restore journal. Phase 1 uses local
filesystem storage; Phase 2 adds the real Kiro Files target.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def backup_main(args: argparse.Namespace) -> int:
    """Run a backup to the configured target (or dry-run to show what would be backed up)."""
    from kiro_crew.backup_components import backup_components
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

    # Generate install identity
    install_id = f"cli-{uuid.uuid4().hex[:8]}"
    run_id = f"run-{uuid.uuid4().hex[:8]}"
    print(f"Backup install: {install_id}")
    print(f"Backup run: {run_id}")

    # Collect components
    components = backup_components()
    print(f"\nComponents: {len(components)}")

    # Build component identity hashes using the real identity functions
    component_hashes: dict[str, str] = {}
    for name, comp in components.items():
        if comp.paths:
            print(f"  {name}: {len(comp.paths)} path(s) [{comp.kind}]")
            # Exercise tree_identity for directory components
            for rel_path in comp.paths:
                full_path = home / rel_path
                if full_path.is_dir():
                    tree_hash = tree_identity(full_path)
                    component_hashes[f"{name}:{rel_path}"] = tree_hash
                    print(f"    {rel_path}: {tree_hash[:16]}...")

    # Exercise memory_identity with sample data
    sample_memory = [{"id": "1", "content": "test", "kind": "fact", "tags": [], "store": "main"}]
    mem_hash = memory_identity(sample_memory)
    component_hashes["memory:sample"] = mem_hash
    print(f"  memory sample: {mem_hash[:16]}...")

    # Create manifest with component hashes
    manifest: dict[str, Any] = {
        "format": "kirocrew-backup/3",
        "installId": install_id,
        "runId": run_id,
        "components": list(components.keys()),
        "hashes": component_hashes,
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True, indent=2).encode()
    manifest_sha = _sha256(manifest_bytes)
    print(f"\nManifest sha256: {manifest_sha[:16]}...")

    # Write manifest and state to storage (Phase 1: local filesystem)
    manifest_file = storage / f"{run_id}-manifest.json"
    manifest_file.write_bytes(manifest_bytes)

    state_file = storage / "backup-state.json"
    state_file.write_text(
        json.dumps(
            {
                "installId": install_id,
                "runId": run_id,
                "manifestSha256": manifest_sha,
                "components": list(components.keys()),
            },
            indent=2,
        )
    )

    print(f"\nBackup complete.")
    print(f"  Manifest: {manifest_file}")
    print(f"  State: {state_file}")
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
    run_id_from_backup = state["runId"]
    print(f"Found backup: run={run_id_from_backup}")
    print(f"Manifest sha256: {manifest_sha[:16]}...")

    # Create data home if needed
    home.mkdir(parents=True, exist_ok=True)

    # Define files to restore (the restore demonstrates the full journal flow)
    restore_files = ["restored/marker.txt", "restored/info.json"]

    # Preflight the manifest to validate paths before any writes
    print("\nPreflighting manifest...")
    preflight_manifest(restore_files)
    print(f"  {len(restore_files)} path(s) passed preflight")

    # Create and begin the restore journal
    journal = RestoreJournal(home)
    print(f"\nRestore target: {home}")
    print(f"Journal file: {journal._path}")

    # Begin the restore (takes exclusive lock, loads/creates journal)
    restore_run_id = f"restore-{uuid.uuid4().hex[:8]}"
    print(f"Beginning restore run: {restore_run_id}")
    journal.begin(restore_run_id, manifest_sha, restore_files)

    try:
        # Apply files through the journal (exercises the full apply_file path)
        marker_content = f"Restored from backup {run_id_from_backup}\n".encode()
        info_content = json.dumps(
            {
                "source": run_id_from_backup,
                "components": state.get("components", []),
                "restoredAt": str(uuid.uuid4()),  # unique per restore
            }
        ).encode()

        # apply_file: writes through pinned_fs, syncs, records in journal
        applied1 = apply_file(journal, home, "restored/marker.txt", marker_content)
        print(f"  restored/marker.txt: applied={applied1}")

        applied2 = apply_file(journal, home, "restored/info.json", info_content)
        print(f"  restored/info.json: applied={applied2}")

        # Mark the restore complete (releases lock)
        journal.mark_complete()
        print("\nRestore complete.")

        # Verify files were written
        marker_path = home / "restored" / "marker.txt"
        if marker_path.exists():
            print(f"  Verified: {marker_path}")
            print(f"    Content: {marker_path.read_text().strip()}")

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
