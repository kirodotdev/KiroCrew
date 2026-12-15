#!/usr/bin/env python3
"""check_app_sdk_level_files.py -- the App Kit seam level never goes down.

The level is the highest ``<N>.txt`` in ``src/kiro_crew/apps/sdk_levels/`` (the
gateway, ``src/kiro_crew/apps/app_sdk_level.py``) and in its copy
``website/src/app-sdk/levels/`` (the dashboard), so removing or renaming a file the
base already has would lower it or leave a gap that a host at a higher level was
promised. This gate refuses exactly that: in both folders, every level file present
at the base must still be present, under the same name, in the tree being checked.

Measured against the base only, so a pull request may rename or remove a level
file it added itself and has not merged: the base does not have it. A revert of a
feature keeps that feature's level file.

    APP_SDK_LEVEL_BASE_REF=origin/main python3 scripts/check_app_sdk_level_files.py
    python3 scripts/check_app_sdk_level_files.py --test

With no base ref it prints that it has nothing to compare and exits 0.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEVEL_DIRS = ("src/kiro_crew/apps/sdk_levels", "website/src/app-sdk/levels")


def problems(base_names: set[str], head_names: set[str], folder: str = LEVEL_DIRS[0]) -> list[str]:
    """One line per level file the base has and the checked tree lacks in *folder*."""
    return [
        f"{folder}/{name} is on the base and missing here: once a level file is on main it is never removed or renamed"
        for name in sorted(base_names - head_names)
    ]


def _names_at(rev: str, folder: str) -> set[str]:
    present = subprocess.run(["git", "cat-file", "-e", f"{rev}^{{commit}}"], cwd=ROOT, check=False)
    if present.returncode != 0:
        raise SystemExit(
            f"::error::check_app_sdk_level_files: base {rev} is not in this clone; fetch it first"
        )
    out = subprocess.run(
        ["git", "ls-tree", "-z", "--name-only", f"{rev}:{folder}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    # A base from before the folder existed has no level files to keep.
    return {name for name in out.stdout.split("\0") if name} if out.returncode == 0 else set()


def _names_here(folder: str) -> set[str]:
    path = ROOT / folder
    return {child.name for child in path.iterdir()} if path.is_dir() else set()


def self_test() -> int:
    base = {"89.txt", "90.txt"}
    cases = [
        ("adds a level", base | {"91.txt"}, 0),
        ("renames its own unmerged file", base | {"92.txt"}, 0),
        ("removes a base file", {"89.txt"}, 1),
        ("renames a base file", {"89.txt", "91.txt"}, 1),
    ]
    failed = [label for label, head, want in cases if len(problems(base, head)) != want]
    for label in failed:
        print(f"::error::check_app_sdk_level_files self-test: '{label}' gave the wrong verdict")
    if not failed:
        print(f"check_app_sdk_level_files self-test: {len(cases)} cases pass")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--test" in argv:
        return self_test()
    base = os.environ.get("APP_SDK_LEVEL_BASE_REF", "").strip()
    if not base:
        print("check_app_sdk_level_files: no APP_SDK_LEVEL_BASE_REF, nothing to compare")
        return 0
    sys.path.insert(0, str(ROOT / "scripts"))
    import ratchet_scope  # noqa: E402  (a sibling script, not a package)

    resolved = ratchet_scope.resolve_base(base)
    found = [
        line
        for folder in LEVEL_DIRS
        for line in problems(_names_at(resolved, folder), _names_here(folder), folder)
    ]
    for line in found:
        print(f"::error::{line}")
    if not found:
        print(
            "check_app_sdk_level_files: every level file on the base is still here, in both folders"
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
