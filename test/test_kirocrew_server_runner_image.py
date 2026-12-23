"""The runner image's own check, and what is built from it.

``deploy/kirocrew-server/check-image.sh`` starts every program a runner and its leases
rely on. CI runs it in the real image (``docker-smoke.yml``); here it runs against
stand-in programs, to show that one which is there but cannot start is caught.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.kirocrew_server.pools import cloud_sandboxes
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "deploy" / "kirocrew-server" / "check-image.sh"
PROGRAMS = ("docker", "dockerd", "podman", "aws", "kirocrew", "python3")
#: Print their usage and exit with 1 when they are given nothing to map.
MAPPERS = ("newuidmap", "newgidmap")

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the image runs POSIX shell")


def _program(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def image(tmp_path: Path) -> Path:
    """A folder of programs that all start, and the shell tools the check uses."""
    programs = tmp_path / "bin"
    programs.mkdir()
    for name in PROGRAMS:
        _program(programs, name, "exit 0")
    for name in MAPPERS:
        _program(programs, name, 'echo "usage: $0 <pid>" >&2; exit 1')
    for tool in ("sh", "mktemp", "rm", "timeout", "tail", "sed", "grep"):
        found = shutil.which(tool)
        assert found, f"{tool} is needed to run the image's check"
        (programs / tool).symlink_to(found)
    return programs


def _sh(image: Path, *argv: str) -> "subprocess.CompletedProcess[str]":
    env = {"PATH": str(image), "TMPDIR": str(image.parent)}
    return subprocess.run(
        [str(image / "sh"), *argv],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def test_an_image_whose_programs_all_start_passes(image: Path) -> None:
    done = _sh(image, str(CHECK))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "FAILED" not in done.stdout


@pytest.mark.parametrize("name", [*PROGRAMS, *MAPPERS])
def test_a_program_that_is_there_but_cannot_start_is_named(image: Path, name: str) -> None:
    _program(image, name, 'echo "error while loading shared libraries" >&2; exit 127')
    done = _sh(image, str(CHECK))
    assert done.returncode == 1
    failed = [line for line in done.stdout.splitlines() if line.startswith("FAILED")]
    assert failed and "loading shared libraries" in done.stdout
    # Every other program is still checked, so one build names all that is missing.
    assert done.stdout.count("ok  ") + len(failed) == 11


def test_an_engine_that_starts_but_never_answers_is_caught(image: Path) -> None:
    done = _sh(image, str(CHECK), "--engine")
    assert done.returncode == 1 and "engine did not answer" in done.stdout
    _program(image, "python3", """echo '{"jsonrpc":"2.0","id":1,"result":{}}'""")
    assert _sh(image, str(CHECK), "--engine").returncode == 0


@pytest.mark.parametrize("broken", ["kirocrew", "python3"])
def test_a_sandbox_template_is_not_built_with_a_wheel_that_cannot_run(
    image: Path, broken: str
) -> None:
    run = cloud_sandboxes.template_dockerfile().rpartition("\nRUN ")[2]
    assert _sh(image, "-c", run).returncode == 0
    _program(image, broken, "exit 1")
    assert _sh(image, "-c", run).returncode != 0


def test_every_file_the_image_copies_reaches_the_build() -> None:
    """``.dockerignore`` leaves ``deploy/`` out but for what it names."""
    recipe = ROOT / "deploy" / "kirocrew-server" / "Dockerfile.runner"
    copied = [
        shlex.split(line)[-2]
        for line in recipe.read_text(encoding="utf-8").splitlines()
        if line.startswith("COPY ")
    ]
    kept = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert copied and all(f"!{source}" in kept for source in copied)
    assert all(os.access(ROOT / source, os.X_OK) for source in copied)
