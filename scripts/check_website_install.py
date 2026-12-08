#!/usr/bin/env python3
"""check_website_install.py -- is ``website/node_modules`` the install ``package-lock.json`` locks?

A worktree reused across rebases keeps the ``node_modules`` it was installed with.
When main later adds, removes or bumps a package, every website gate (vitest, the
build, tsc, the bundle gate) fails on an import the old install cannot resolve, and
that failure reads as a defect in the branch. This check names the real cause first.

npm writes ``node_modules/.package-lock.json`` on every install: the packages it put
on disk, keyed and versioned as in ``package-lock.json``. The install matches when

* every package installed is locked, at the locked version, and
* every locked package is installed, except an optional one (``optional`` or
  ``devOptional``), which npm skips on a platform it does not support.

Exit 0 when the install matches, 2 (with the reason and ``run `npm ci` in website/``)
when it is missing, unreadable or differs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_NAMES_SHOWN = 3
RUN_NPM_CI = "run `npm ci` in website/"


def _locked_packages(lockfile: Path) -> dict[str, dict]:
    packages = json.loads(lockfile.read_text(encoding="utf-8"))["packages"]
    if not isinstance(packages, dict):
        raise ValueError("its packages entry is not an object")
    return packages


def _listed(kind: str, names: list[str]) -> str:
    shown = ", ".join(names[:_NAMES_SHOWN])
    more = len(names) - _NAMES_SHOWN
    return f"{kind}: {shown}" + (f" and {more} more" if more > 0 else "")


def install_mismatch(website: Path) -> str | None:
    """Why ``website/node_modules`` is not the locked install, or None when it is."""
    installed_lock = website / "node_modules" / ".package-lock.json"
    if not installed_lock.is_file():
        return f"website/node_modules has no .package-lock.json to check; {RUN_NPM_CI}"
    try:
        locked = _locked_packages(website / "package-lock.json")
        installed = _locked_packages(installed_lock)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"cannot compare website/node_modules with website/package-lock.json ({exc}); {RUN_NPM_CI}"

    def name(key: str) -> str:
        return key.removeprefix("node_modules/")

    # The root project entry ("") describes package.json itself, not an installed package.
    locked.pop("", None)
    changed = [
        f"{name(key)} {entry.get('version')} installed, {locked[key].get('version')} locked"
        for key, entry in installed.items()
        if key in locked and entry.get("version") != locked[key].get("version")
    ]
    missing = [
        name(key)
        for key, entry in locked.items()
        if key not in installed and not (entry.get("optional") or entry.get("devOptional"))
    ]
    extra = [name(key) for key in installed if key not in locked]
    differences = [
        _listed(kind, names)
        for kind, names in (
            ("not installed", missing),
            ("other version", changed),
            ("not locked", extra),
        )
        if names
    ]
    if not differences:
        return None
    return (
        "website/node_modules does not match website/package-lock.json ("
        + "; ".join(differences)
        + f"); {RUN_NPM_CI}"
    )


def main() -> int:
    problem = install_mismatch(_REPO_ROOT / "website")
    if problem is not None:
        print(f"check_website_install: {problem}", file=sys.stderr)
        return 2
    print("check_website_install: website/node_modules matches website/package-lock.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
