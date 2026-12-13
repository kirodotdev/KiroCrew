#!/usr/bin/env python3
"""Regenerate the npm section of THIRD-PARTY-NOTICES from the dashboard's packages.

The section runs from the top of the file to its first hand-written heading,
``## Bundled Fonts``. It lists every production package of
``website/package-lock.json`` (each entry npm marks neither dev nor devOptional)
with the license, author and homepage its ``package.json`` declares and the text
of the license and notice files at its package root. A package limited to some platforms (an
``os`` or ``cpu`` field) is left out: npm installs only the host's own, and its
native binary is not part of the dashboard's bundle. Everything from that
heading on is written by hand and kept as it is.

It reads the installed packages, so run ``npm ci`` in ``website/`` first.

Usage: ``python3 scripts/npm_notices.py`` rewrites the section;
``--check`` exits 1, writing nothing, when the committed section is stale.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICES = ROOT / "THIRD-PARTY-NOTICES"
WEBSITE = ROOT / "website"

_HAND_WRITTEN = "\n---\n\n## Bundled Fonts\n"
_HEADER = """\
THIRD-PARTY SOFTWARE NOTICES AND INFORMATION
=============================================

This project incorporates components from the projects listed below.
The original copyright notices and the licenses under which Kiro Crew
received such components are set forth below.

Total production packages: {count}
"""
_LICENSE_STEMS = ("LICENSE", "LICENCE", "COPYING")
_LICENSE_PREFIXES = ("LICENSE-", "LICENCE-")
# An Apache-2.0 package's NOTICE carries attributions its license asks to keep.
_NOTICE_STEMS = ("NOTICE", "THIRD-PARTY-NOTICES")
# A script that writes a license (cytoscape's license-update.mjs) is not one.
_SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs")

# Facts a package's own package.json does not carry, kept by hand per version. A
# version bump fails the run until its lines are checked and re-keyed.
KEPT_LINES = {
    ("heic-to", "1.6.6"): (
        "- Source: https://github.com/hoppergee/heic-to/tree/v1.6.6 (bundles libheif 1.23.6,"
        " https://github.com/strukturag/libheif, and libde265,"
        " https://github.com/strukturag/libde265, both LGPL-3.0)",
        "- Shipped unmodified as its own lazily loaded chunk,"
        " website/dist/assets/heic-to-<hash>.js",
    ),
    ("khroma", "2.1.0"): ("- License: MIT",),
}


def packages(lock: dict) -> list[tuple[str, str, str]]:
    """``(name, version, path)`` of each production package in a parsed lockfile,
    one per name and version, sorted."""
    found: dict[tuple[str, str], str] = {}
    for path, entry in lock["packages"].items():
        if not path or entry.get("dev") or entry.get("devOptional"):
            continue
        if "os" in entry or "cpu" in entry:
            continue
        name = entry.get("name") or path.rsplit("node_modules/", 1)[-1]
        found.setdefault((name, entry["version"]), path)
    return [(name, version, path) for (name, version), path in sorted(found.items())]


def _is_license_or_notice(path: Path) -> bool:
    name = path.name.upper()
    if not path.is_file() or path.suffix.lower() in _SCRIPT_SUFFIXES:
        return False
    stem = name.split(".", 1)[0]
    return stem in _LICENSE_STEMS + _NOTICE_STEMS or name.startswith(_LICENSE_PREFIXES)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path} is not UTF-8 text ({exc.reason} at byte {exc.start})") from exc


def _entry(name: str, version: str, package: Path, kept: tuple[str, ...]) -> str:
    meta = json.loads((package / "package.json").read_bytes())
    lines = [f"## {name} v{version}", ""]
    license_ = meta.get("license") or ", ".join(e["type"] for e in meta.get("licenses", []))
    author = meta.get("author")
    author = author.get("name") if isinstance(author, dict) else author
    homepage = meta.get("homepage")
    if not homepage:
        repository = meta.get("repository")
        homepage = repository.get("url") if isinstance(repository, dict) else repository
        homepage = homepage and homepage.removeprefix("git+").removesuffix(".git")
    for label, value in (("License", license_), ("Author", author), ("Homepage", homepage)):
        if value:
            lines.append(f"- {label}: {value}")
    lines += kept
    # By name, not by Path: a Windows path sorts case-insensitively.
    files = sorted(package.iterdir(), key=lambda p: p.name)
    text = "\n\n".join(_text(p) for p in files if _is_license_or_notice(p))
    return "\n".join(lines) + "\n" + (f"\n```\n{text}\n```\n" if text else "")


def regenerate(website: Path, notices: str, kept: dict) -> str:
    """*notices* with its npm section rebuilt from the packages installed in *website*."""
    if _HAND_WRITTEN not in notices:
        raise ValueError(f"no {_HAND_WRITTEN.strip()!r} heading to end the npm section at")
    listed = packages(json.loads((website / "package-lock.json").read_bytes()))
    missing = [path for _, _, path in listed if not (website / path / "package.json").is_file()]
    if missing:
        raise ValueError(f"not installed (run npm ci in website/): {', '.join(missing)}")
    stale = sorted(set(kept) - {(name, version) for name, version, _ in listed})
    if stale:
        raise ValueError(f"KEPT_LINES names a package version no longer installed: {stale}")
    entries = [
        _entry(name, version, website / path, kept.get((name, version), ()))
        for name, version, path in listed
    ]
    section = _HEADER.format(count=len(entries)) + "".join(f"\n---\n\n{e}" for e in entries)
    return section + _HAND_WRITTEN + notices.split(_HAND_WRITTEN, 1)[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when the section is stale")
    args = parser.parse_args(argv)
    current = NOTICES.read_text(encoding="utf-8")
    try:
        fresh = regenerate(WEBSITE, current, KEPT_LINES)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if fresh == current:
        return 0
    if args.check:
        print(
            "ERROR: the npm section of THIRD-PARTY-NOTICES does not match website/'s"
            " production packages. Run `npm ci` in website/, then"
            " `python3 scripts/npm_notices.py`, and commit the result.",
            file=sys.stderr,
        )
        return 1
    NOTICES.write_text(fresh, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
