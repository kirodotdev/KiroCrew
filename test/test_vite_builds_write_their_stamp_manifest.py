"""Every vite build of the dashboard writes its own auto stamp manifest first.

The auto stamp plugin (``website/scripts/lib/ui-auto-stamp.mjs``) stamps JSX
from ``website/node_modules/.cache/kc-ui-auto/sites.json``. That file has to
come from the text the build is about to compile: the plugin fails a build on
any listed file whose text changed since the manifest was written, and with no
manifest it stamps nothing, so the bundle lacks the stamps and the auto tier the
shipped one carries. ``npm run build`` runs the generator as its first step.

This test finds every place a build starts from a command line (the
``website/package.json`` scripts, every workflow step and the prepare-pr
profile) and holds each direct ``vite build`` to a manifest writer earlier in
the same command chain or job, so a new build path without one fails here. Builds
a script starts from JavaScript are outside this scan: the i18n render gate
(``website/scripts/check-i18n-render.mjs``) and the Overview suppression
capture (``website/scripts/capture-overview-builtin-suppression.mjs``) each
write their own manifest first.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_JSON = REPO_ROOT / "website" / "package.json"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
PROFILE = (
    REPO_ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "profiles"
    / "kirocrew.json"
)

# A direct build: `vite build`, `npx vite build`, `node .../vite/bin/vite.js build`.
_VITE_BUILD = re.compile(r"\bvite(?:\.js)?\s+build\b")
# The generator writing the manifest: any invocation that passes --sites-out.
_GENERATOR_WRITE = re.compile(r"\bgen-ui-index\.mjs\b.*\s--sites-out\s")
_NPM_RUN = re.compile(r"\bnpm(?:\s+--prefix\s+\S+)?\s+run(?:\s+--silent)?\s+([A-Za-z0-9:_-]+)")

_SCRIPTS: dict[str, str] = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["scripts"]


def _commands(text: str) -> list[str]:
    """The commands of a shell chain, in order, with comment lines dropped."""
    kept = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return [c.strip() for c in re.split(r"&&|\|\||;|\n", kept) if c.strip()]


def _writes_manifest(command: str, seen: frozenset[str] = frozenset()) -> bool:
    """True when ``command`` writes the manifest, itself or through an npm script."""
    if _GENERATOR_WRITE.search(command):
        return True
    match = _NPM_RUN.search(command)
    if not match or match.group(1) in seen or match.group(1) not in _SCRIPTS:
        return False
    name = match.group(1)
    return any(_writes_manifest(c, seen | {name}) for c in _commands(_SCRIPTS[name]))


def _entry_points() -> list[tuple[str, bool]]:
    """(where, whether the manifest is written before it) for every direct vite build."""
    found: list[tuple[str, bool]] = []

    def chain(where: str, commands: list[str], written: bool = False) -> bool:
        for command in commands:
            if _VITE_BUILD.search(command):
                found.append((where, written))
            written = written or _writes_manifest(command)
        return written

    for name, command in _SCRIPTS.items():
        chain(f"website/package.json scripts.{name}", _commands(command))
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        # This runs at import, on every worker: parse only a workflow that can hold a build.
        if not _VITE_BUILD.search(text):
            continue
        jobs = (yaml.safe_load(text) or {}).get("jobs") or {}
        for job_id, job in jobs.items():
            written = False
            for index, step in enumerate((job or {}).get("steps") or []):
                run = step.get("run")
                if isinstance(run, str):
                    label = step.get("name") or f"steps[{index}]"
                    where = f".github/workflows/{path.name} jobs.{job_id}: {label}"
                    written = chain(where, _commands(run), written)
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    for key in ("setup", "gates"):
        for index, command in enumerate(profile.get(key) or []):
            chain(f"profiles/kirocrew.json {key}[{index}]", _commands(command))
    return found


_ENTRY_POINTS = _entry_points()


def test_the_scan_sees_every_kind_of_build_entry_point() -> None:
    """A scan that found no build would pass every row below by measuring nothing."""
    where = [w for w, _ in _ENTRY_POINTS]
    for expected in (
        "website/package.json scripts.build",
        "website/package.json scripts.analyze",
        "website/package.json scripts.bench:render:build",
        ".github/workflows/ci.yml jobs.bundle-size: Build in analyze mode",
        ".github/workflows/main-ratchet-audit.yml jobs.",
        "profiles/kirocrew.json gates[",
    ):
        assert any(w.startswith(expected) for w in where), (expected, where)


@pytest.mark.parametrize(("where", "written"), _ENTRY_POINTS, ids=[w for w, _ in _ENTRY_POINTS])
def test_every_vite_build_writes_its_stamp_manifest_first(where: str, written: bool) -> None:
    assert written, (
        f"{where} runs a vite build without writing the auto stamp manifest first. "
        "Run `npm run gen:ui:auto` before it, the way `npm run build` runs the "
        "generator before its own build."
    )
