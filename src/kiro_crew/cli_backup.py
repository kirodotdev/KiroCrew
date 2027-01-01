"""CLI commands for Kiro Crew cloud backup and restore.

The ``kirocrew backup`` command exercises the backup infrastructure: BackupTarget,
BackupIdentity, component listing, and the restore journal. Phase 1 demonstrates the
infrastructure with dry-run and local operations; Phase 2 adds the real Kiro Files target.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import _SubParsersAction


def backup_main(args: argparse.Namespace) -> int:
    """Run a backup to the configured target (or dry-run to show what would be backed up)."""
    from kiro_crew.backup_components import backup_components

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

    # Phase 1: no real target, just demonstrate the infrastructure
    if not getattr(args, "fake", None):
        print("Error: --fake <path> required (real target in Phase 2)", file=sys.stderr)
        print("Use --dry-run to see what would be backed up", file=sys.stderr)
        return 1

    storage = Path(args.fake)
    storage.mkdir(parents=True, exist_ok=True)

    # Collect components
    components = backup_components()
    print(f"Backing up {len(components)} component(s) from {home}")

    for name, comp in components.items():
        if comp.paths:
            print(f"  {name}: {len(comp.paths)} path(s) [{comp.kind}]")

    print(f"\nStorage: {storage}")
    print("(Full backup flow with real target in Phase 2)")
    return 0


def restore_main(args: argparse.Namespace) -> int:
    """Restore from a backup target to this data home."""
    from kiro_crew.restore_journal import RestoreJournal

    home = Path(args.home) if args.home else _default_home()

    # Phase 1: require --fake for now
    if not getattr(args, "fake", None):
        print("Error: --fake <path> required (real target in Phase 2)", file=sys.stderr)
        return 1

    storage = Path(args.fake)
    if not storage.is_dir():
        print(f"Error: fake storage does not exist: {storage}", file=sys.stderr)
        return 1

    # Create data home if needed
    home.mkdir(parents=True, exist_ok=True)

    # Demonstrate the restore journal path
    journal = RestoreJournal(home)
    print(f"Restore target: {home}")
    print(f"Journal file: {journal._path}")
    print(f"Storage: {storage}")
    print("(Full restore flow with real target in Phase 2)")

    return 0


def _default_home() -> Path:
    """The default data home from the environment or platform default."""
    import os

    env_home = os.environ.get("KIRO_CREW_HOME")
    if env_home:
        return Path(env_home)
    # Fall back to platform default
    from kiro_crew.platform_compat import data_home

    return data_home()


def register_backup_parser(sub: "_SubParsersAction[argparse.ArgumentParser]") -> None:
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
