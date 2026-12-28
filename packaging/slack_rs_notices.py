"""Write the notices file for the Rust build of the Slack channel server.

``build-platform-wheels.yml`` runs this on each leg right after it builds
``channel-servers/slack-rs``, and ``scripts/kas_platform_wheel.py`` puts the file
beside the binary in the platform wheel. It names every crate the binary is built
from for this host (``cargo metadata --filter-platform``), with its version, its
declared license and the text of each license and notice file at the crate's root.
A text several crates share is written once, after the list of crates that carry
it. A crate with no license file fails the build, so a new dependency cannot ship
without its license text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

# Upper-case file-name prefixes of the license and notice files a crate keeps at
# its root (``LICENSE-MIT``, ``LICENSE.txt``, ``COPYING``, ``NOTICE`` ...).
_LICENSE_PREFIXES = ("LICENSE", "LICENCE", "COPYING", "UNLICENSE")
_NOTICE_PREFIXES = ("NOTICE", "THIRD-PARTY", "THIRD_PARTY")

_HEADER = """\
THIRD-PARTY SOFTWARE NOTICES: KIRO CREW SLACK CHANNEL SERVER (RUST BUILD)
=========================================================================

The kirocrew-channel-slack binary beside this file is built from the Rust crates
listed below. Each entry names the crate, its version and its declared license.
The license and notice texts follow, each once, after the crates that carry it.
"""


def _host_triple() -> str:
    out = subprocess.run(
        ["rustc", "-vV"], capture_output=True, text=True, check=True, encoding="utf-8"
    ).stdout
    for line in out.splitlines():
        if line.startswith("host: "):
            return line.split(": ", 1)[1].strip()
    raise SystemExit("rustc -vV printed no host triple")


def _metadata(manifest: Path, target: str) -> dict:
    out = subprocess.run(
        [
            "cargo",
            "metadata",
            "--format-version",
            "1",
            "--locked",
            "--manifest-path",
            str(manifest),
            "--filter-platform",
            target,
        ],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    ).stdout
    return json.loads(out)


def _texts(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.iterdir()
        if p.is_file() and p.name.upper().startswith(_LICENSE_PREFIXES + _NOTICE_PREFIXES)
    )


def render(meta: dict) -> str:
    """The notices text for the crates in *meta*'s resolve, the root crate left out."""
    packages = {p["id"]: p for p in meta["packages"]}
    root = meta["resolve"]["root"]
    crates = sorted(
        (packages[n["id"]] for n in meta["resolve"]["nodes"] if n["id"] != root),
        key=lambda p: (p["name"], p["version"]),
    )
    missing: list[str] = []
    entries: list[str] = []
    by_text: dict[str, tuple[str, list[str]]] = {}
    for crate in crates:
        label = f"{crate['name']} {crate['version']}"
        files = _texts(Path(crate["manifest_path"]).parent)
        if not any(f.name.upper().startswith(_LICENSE_PREFIXES) for f in files):
            missing.append(label)
            continue
        entries.append(f"- {label} -- {crate.get('license') or 'see its license file'}")
        for path in files:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            by_text.setdefault(digest, (text, []))[1].append(f"{label} ({path.name})")
    if missing:
        raise SystemExit("crates with no license file: " + ", ".join(missing))
    parts = [_HEADER, "Crates", "------", *entries, ""]
    for text, owners in by_text.values():
        parts += ["=" * 72, "Carried by: " + "; ".join(owners), "-" * 72, text, ""]
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="slack_rs_notices.py")
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--target", default="", help="Rust target triple; the host's by default")
    args = ap.parse_args(argv)
    meta = _metadata(args.manifest, args.target or _host_triple())
    args.output.write_text(render(meta), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
