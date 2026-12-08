"""Write the notices file for a staged copy of the KAS engine.

Both writers of a shipped engine run this right after they stage it:
``stage_kas_bundle`` in ``packaging/build-desktop.sh`` (the desktop app) and
``stage_engine`` in ``scripts/kas_platform_wheel.py`` (the platform wheels). The
file it writes, in the engine's version directory beside ``install.json``, names
the Node.js runtime and every npm package in the engine's ``node_modules``, each
with the license and notice files at its package root, as paths relative to that
directory.

A package with no license file there takes its license text from the files in
``packaging/kas-licenses/<package name>-<version>/``, and that text is written
into the notices file. Any other package with no license text fails the build,
so a new engine pin cannot ship a package without one. The engine's own package
is part of the product, not a third party's: it is listed with its notice files
and is not held to that rule.

Code from other projects compiled into a package's binaries (a library linked
into its native addon, a grammar built into its WebAssembly file) has its
license and notice texts in subfolders of that same folder, one per project.
They are written under the package, each under its path, whether or not the
package ships a license file of its own.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path

# Upper-case file-name stems (the part before the first dot) of the license files a
# package keeps at its root; ``LICENSE-MIT.txt`` matches by prefix.
_LICENSE_STEMS = ("LICENSE", "LICENCE", "COPYING")
_LICENSE_PREFIXES = ("LICENSE-", "LICENCE-")
# Listed beside the license files, but not license text on their own.
_NOTICE_STEMS = ("NOTICE", "THIRD-PARTY-NOTICES")

_HEADER = """\
THIRD-PARTY SOFTWARE NOTICES: BUNDLED KAS ENGINE
================================================

This directory holds the KAS engine, the Node.js runtime it runs on, and the
npm packages listed below. Each entry names the license and notice files that
ship with it, relative to this file's directory, or carries the license text
itself. The texts of code a package's binaries compile in from other projects
follow its entry, each after the project and file it comes from.
"""


def _stem(path: Path) -> str:
    return path.name.upper().split(".", 1)[0]


def _is_license(path: Path) -> bool:
    stem = _stem(path)
    return stem in _LICENSE_STEMS or stem.startswith(_LICENSE_PREFIXES)


def packages(node_modules: Path) -> Iterator[Path]:
    """Every package directory under *node_modules*, scoped and nested ones included."""
    for entry in sorted(node_modules.iterdir()):
        for package in sorted(entry.iterdir()) if entry.name.startswith("@") else [entry]:
            if (package / "package.json").is_file():
                yield package
                if (package / "node_modules").is_dir():
                    yield from packages(package / "node_modules")


def render(home: Path, extra_licenses: Path) -> tuple[str, list[str]]:
    """The notices text for the engine staged at *home* (its version directory), and a
    line for each component that has no license text."""
    record = json.loads((home / "install.json").read_bytes())
    sections = [_HEADER]
    missing = []

    # The record's node_bin is node/<the archive's one directory>/...; Node's
    # LICENSE is at the top of that directory, and the trim keeps it.
    node = Path(record["node_bin"]).parts
    node_license = home / node[0] / node[1] / "LICENSE"
    heading = f"Node.js {record['node_version']}"
    if node_license.is_file():
        sections.append(f"{heading}\n  {node_license.relative_to(home).as_posix()}\n")
    else:
        missing.append(f"{heading}: no LICENSE in its distribution directory")

    for package in packages(home / "bundle" / "node_modules"):
        meta = json.loads((package / "package.json").read_bytes())
        files = sorted(
            p
            for p in package.iterdir()
            if p.is_file() and (_is_license(p) or _stem(p) in _NOTICE_STEMS)
        )
        heading = f"{meta['name']} {meta['version']}"
        entry = heading + "\n" + "".join(f"  {p.relative_to(home).as_posix()}\n" for p in files)
        kept_name = f"{meta['name']}-{meta['version']}"
        kept = extra_licenses / kept_name
        if meta["name"] != record["package"] and not any(_is_license(p) for p in files):
            texts = sorted(p for p in kept.iterdir() if p.is_file()) if kept.is_dir() else []
            if not texts:
                missing.append(
                    f"{heading}: add its license text under {extra_licenses.name}/{kept_name}/"
                )
                continue
            entry += (
                "  Its package ships no license file; the license text kept for it follows.\n\n"
                + "\n".join(p.read_text(encoding="utf-8") for p in texts)
            )
        sections.append(entry + _compiled_in(kept))
    return "\n".join(sections), missing


def _compiled_in(kept: Path) -> str:
    """The texts in *kept*'s subfolders, for the code other projects compiled into the
    package's binaries, each under its path relative to *kept*."""
    texts = (
        sorted(
            (p for p in kept.rglob("*") if p.is_file() and p.parent != kept),
            key=lambda p: p.relative_to(kept).as_posix(),
        )
        if kept.is_dir()
        else []
    )
    if not texts:
        return ""
    # utf-8-sig: some upstream license files start with a byte order mark; some end
    # without a newline, and the next heading must still start on a line of its own.
    return "\n  Its binaries compile in code from other projects; their texts follow.\n" + "".join(
        f"\n  {p.relative_to(kept).as_posix()}\n\n{p.read_text(encoding='utf-8-sig').rstrip()}\n"
        for p in texts
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="the notices file to write, in the engine's version directory",
    )
    parser.add_argument(
        "--extra-licenses",
        type=Path,
        required=True,
        help="license texts for packages that ship none",
    )
    args = parser.parse_args(argv)
    text, missing = render(args.output.parent, args.extra_licenses)
    if missing:
        print("ERROR: no license text for:", *missing, sep="\n  ", file=sys.stderr)
        return 1
    args.output.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
