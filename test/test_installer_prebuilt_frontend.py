"""``install.sh`` keeps a staged prebuilt dashboard only when it matches the clone.

A cloud crew launched from a release stages that release's signed prebuilt dashboard
into ``src/kiro_crew/static/dist`` and sets ``KIROCREW_PREBUILT_FRONTEND=1``. The
Build step then skips npm and vite, but only when the bundle's ``build-id.json``
``websiteTree`` equals the clone's own ``HEAD:website``; anything else builds as before.

These tests lift the frontend half of the real Build step (from ``step "Build"`` to the
Python venv) verbatim and run it in a throwaway git clone with a fake ``npm`` and
``node`` on ``PATH`` that only record their calls, rather than executing the installer.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = REPO_ROOT / "install.sh"
_OK_LINE = "Using the prebuilt dashboard (built from this website/ tree)"

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="POSIX shell installer; not exercised on native Windows"
)


def _frontend_build_step() -> str:
    text = INSTALL_SH.read_text(encoding="utf-8")
    start = text.index('step "Build"\n') + len('step "Build"\n')
    end = text.index("# ── Python virtual environment & package ──", start)
    return text[start:end]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    ).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    repo = tmp_path / "clone"
    (repo / "website").mkdir(parents=True)
    (repo / "website" / "package.json").write_text("{}\n", encoding="utf-8")
    (repo / "website" / "package-lock.json").write_text("{}\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "website")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _stage(clone: Path, website_tree: str | None, *, index: bool = True) -> Path:
    dist = clone / "src" / "kiro_crew" / "static" / "dist"
    dist.mkdir(parents=True)
    if index:
        (dist / "index.html").write_text("<!doctype html>\n", encoding="utf-8")
    if website_tree is not None:
        build_id = {"buildId": "0.14.2-1fc2f30", "websiteTree": website_tree}
        (dist / "build-id.json").write_text(json.dumps(build_id), encoding="utf-8")
    return dist


def _run(clone: Path, tmp_path: Path, *, switch: bool) -> tuple[str, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"
    for tool in ("npm", "node"):
        fake = bin_dir / tool
        fake.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{calls}"\nexit 1\n', encoding="utf-8")
        fake.chmod(0o755)
    script = "\n".join(
        [
            "set -euo pipefail",
            'has() { command -v "$1" >/dev/null 2>&1; }',
            'info() { echo "INFO $1"; }',
            'ok() { echo "OK $1"; }',
            'warn() { echo "WARN $1"; }',
            'detail() { echo "DETAIL $1"; }',
            'fail() { echo "FAIL $1"; }',
            'die() { echo "DIE $1"; exit 1; }',
            "spinner() { :; }",
            _frontend_build_step(),
            "echo BUILD-STEP-DONE",
        ]
    )
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "KIROCREW_APP_DIR": str(clone),
        "_py": sys.executable,
    }
    if switch:
        env["KIROCREW_PREBUILT_FRONTEND"] = "1"
    proc = subprocess.run(
        ["bash", "-c", script],
        cwd=clone,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        env=env,
    )
    assert "BUILD-STEP-DONE" in proc.stdout, proc.stdout + proc.stderr
    recorded = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return proc.stdout, [line for line in recorded if line.startswith("npm ")]


def test_a_bundle_built_from_this_tree_skips_npm(clone, tmp_path) -> None:
    dist = _stage(clone, _git(clone, "rev-parse", "HEAD:website"))

    out, npm = _run(clone, tmp_path, switch=True)

    assert npm == []
    assert f"OK {_OK_LINE}" in out
    assert (dist / "index.html").is_file()


@pytest.mark.parametrize(
    "case", ["no-switch", "other-tree", "empty-tree", "no-build-id", "no-index"]
)
def test_anything_else_builds_as_before(clone, tmp_path, case) -> None:
    tree = _git(clone, "rev-parse", "HEAD:website")
    _stage(
        clone,
        {"other-tree": "0" * 40, "empty-tree": "", "no-build-id": None}.get(case, tree),
        index=case != "no-index",
    )

    out, npm = _run(clone, tmp_path, switch=case != "no-switch")

    assert npm, out
    assert npm[0].startswith("npm ci")
    assert _OK_LINE not in out


def test_the_ok_line_is_not_a_frontend_failure_phrase() -> None:
    """The template's failure grep must never read the skip as a build error."""
    from kiro_crew.cloud import ec2

    text = ec2.load_template()
    pattern = text[text.index("fe_err=\"$(grep -aiE '") + len("fe_err=\"$(grep -aiE '") :]
    pattern = pattern[: pattern.index("'")]
    assert not re.search(pattern, _OK_LINE, flags=re.IGNORECASE)
