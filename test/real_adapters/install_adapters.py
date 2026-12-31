"""Install the real adapters into a directory of their own, at the pins or at latest.

Usage: ``install_adapters.py --dest DIR [--latest]``. Run by ``harness-smoke-weekly.yml``.

Pinned (the default): ``package.json`` and ``package-lock.json`` are copied into DIR
and ``npm ci`` installs the locked tree, exactly what the Real Adapter Contract lane
installs; goose is the release ``goose.json`` names, refused unless its sha256 matches.

``--latest``: ``package.json`` is copied WITHOUT its lockfile, each dependency is
rewritten to the release KAS Node Watch would move its pin to today (the highest
release above the pin published at least ``AGED_DAYS`` ago, by
``kas_node_watch.newer_release``; the pin itself when there is none), and ``npm
install`` resolves that tree. The committed manifest is never touched. goose is
chosen from its GitHub releases by the same rule, refused unless it matches the
sha256 digest GitHub publishes for the asset. The manifest's ``overrides`` are kept:
they patch transitive packages, and a newer adapter that cannot install under them is
itself a finding.

The Strands project venv is the hash-locked one in both modes: it is the Python side
of the harness's project environment, not the harness release being watched.

Writes ``DIR/versions.json`` (``{package: version}``, goose under ``goose``) and prints
the overrides the probe tests read, one ``NAME=value`` a line, for ``$GITHUB_ENV``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / ".github" / "scripts"))

# The pin watch's own age rule, so "latest" here is the release its upgrade PR would take.
import kas_node_watch as watch  # noqa: E402

GOOSE_REPO = "aaif-goose/goose"
GOOSE_ASSET = "goose-x86_64-unknown-linux-gnu.tar.bz2"


def _npm(*args: str, cwd: Path) -> str:
    # Only stdout is captured: callers parse it, and it must stay off $GITHUB_ENV.
    # stderr goes to the job log, the only diagnostic a failed install leaves.
    return subprocess.run(
        ["npm", *args],
        cwd=cwd,
        check=True,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        timeout=900,  # flake-ok: bounds an install step of a CI job, not a test wait
    ).stdout.strip()


def _npm_times(package: str) -> dict:
    """The package's npm entry, as far as ``watch.listed_releases`` reads it."""
    return {"time": json.loads(_npm("view", package, "time", "--json", cwd=HERE))}


def latest_versions(dependencies: dict[str, str], now: datetime, entry=None) -> dict[str, str]:
    """Each dependency moved to the release the pin watch would move it to at *now*."""
    entry = entry or _npm_times
    cutoff = watch.aged_cutoff(now)
    return {
        package: watch.newer_release(
            pinned, watch.listed_releases(watch.Pin("", package, "", ""), entry(package)), cutoff
        )
        or pinned
        for package, pinned in dependencies.items()
    }


def _https(url: str) -> str:
    """*url*, refused unless it is https: no file:// or plain-http fetch from CI."""
    if not url.startswith("https://"):
        raise ValueError(f"refusing to fetch a non-https url: {url}")
    return url


def _get_json(url: str) -> Any:
    request = urllib.request.Request(_https(url), headers={"Accept": "application/vnd.github+json"})
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https only, checked by _https above
    with urllib.request.urlopen(
        request, timeout=60
    ) as response:  # noqa: S310 # flake-ok: a CI install step's network bound
        return json.loads(response.read().decode("utf-8"))


def goose_release(latest: bool, now: datetime, releases=None) -> dict:
    """``{version, url, sha256}`` of the goose release to install."""
    pin = json.loads((HERE / "goose.json").read_text(encoding="utf-8"))
    if not latest:
        return pin
    if releases is None:
        releases = _get_json(f"https://api.github.com/repos/{GOOSE_REPO}/releases?per_page=100")
    # The REST shape, read as the `gh release list --json` shape the watch reads.
    listed = watch.listed_releases(
        watch.ROWS["goose"][0],
        [
            {
                "tagName": r["tag_name"],
                "publishedAt": r["published_at"] or "",
                "isDraft": r["draft"],
                "isPrerelease": r["prerelease"],
            }
            for r in releases
        ],
    )
    version = watch.newer_release(pin["version"], listed, watch.aged_cutoff(now))
    if not version:
        return pin
    release = next(r for r in releases if r["tag_name"].removeprefix("v") == version)
    asset = next(a for a in release["assets"] if a["name"] == GOOSE_ASSET)
    digest = asset.get("digest") or ""
    if not digest.startswith("sha256:"):
        # No published digest is no way to tell this asset from a replaced one.
        raise ValueError(f"goose {release['tag_name']}: {GOOSE_ASSET} carries no sha256 digest")
    return {
        "version": release["tag_name"].lstrip("v"),
        "url": asset["browser_download_url"],
        "sha256": digest.removeprefix("sha256:"),
    }


def install_goose(pin: dict, dest: Path) -> Path:
    bin_dir = dest / ".harness-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    archive = bin_dir / GOOSE_ASSET
    url = _https(pin["url"])
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- https only, checked by _https above; the bytes are sha256-checked below
    with urllib.request.urlopen(
        url, timeout=300
    ) as response:  # noqa: S310 # flake-ok: a CI install step's network bound
        archive.write_bytes(response.read())
    found = hashlib.sha256(archive.read_bytes()).hexdigest()
    if found != pin["sha256"]:
        raise ValueError(f"goose {pin['version']}: sha256 {found}, expected {pin['sha256']}")
    with tarfile.open(archive) as tar:
        tar.extractall(bin_dir, filter="data")
    archive.unlink()
    return bin_dir / "goose"


def overrides(dest: Path, goose: Path) -> dict[str, str]:
    """The variables ``test_real_adapter_harness_probe.py`` resolves each adapter from."""
    modules = dest / "node_modules"
    return {
        "KIROCREW_REAL_ADAPTERS_MODULES": str(modules),
        "CODEX_ACP_BIN": str(modules / "@agentclientprotocol/codex-acp/dist/index.js"),
        "OPENCODE_BIN": str(modules / ".bin/opencode"),
        "PI_ACP_BIN": str(modules / "pi-acp/dist/index.js"),
        "PI_ACP_PI_COMMAND": str(modules / ".bin/pi"),
        "CLAUDE_AGENT_ACP_BIN": str(modules / ".bin/claude-agent-acp"),
        "DSH_BIN": str(modules / ".bin/dsh"),
        "STRANDS_BIN": str(modules / ".bin/strands"),
        "GOOSE_BIN": str(goose),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument(
        "--latest",
        action="store_true",
        help="the releases the pin watch would move to, not the pins",
    )
    args = parser.parse_args(argv)
    dest = args.dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((HERE / "package.json").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    if args.latest:
        manifest["dependencies"] = latest_versions(manifest["dependencies"], now)
        (dest / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
        _npm("install", "--no-audit", "--no-fund", cwd=dest)
    else:
        shutil.copy2(HERE / "package.json", dest / "package.json")
        shutil.copy2(HERE / "package-lock.json", dest / "package-lock.json")
        _npm("ci", "--no-audit", "--no-fund", cwd=dest)
    versions = dict(manifest["dependencies"])
    pin = goose_release(args.latest, now)
    goose = install_goose(pin, dest)
    versions["goose"] = pin["version"]
    (dest / "versions.json").write_text(json.dumps(versions, indent=1) + "\n", "utf-8")
    for name, value in overrides(dest, goose).items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
