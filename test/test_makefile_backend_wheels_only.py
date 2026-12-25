"""``make backend`` installs the backend's dependencies from prebuilt wheels only.

On a host below the newest wheels' glibc floor (Amazon Linux 2, glibc 2.26),
``--prefer-binary`` keeps the newest release of a pure-Python parent and then
builds the compiled dependency that release requires from its sdist (pdfplumber
0.11.11 needs Pillow>=13, which has no glibc 2.26 wheel). ``--only-binary :all:``
makes pip step the parent back instead. ``KIROCREW_ALLOW_SOURCE_BUILDS=1`` is the
same opt-in ``install.sh`` reads, and only the exact value ``1`` counts: ``1 `` or
``1 1`` does not.

``make -n`` prints the recipe without running it, so no venv or pip work happens.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO = Path(__file__).parent.parent


def _gnu_make() -> str | None:
    make = shutil.which("make")
    if make is None:
        return None
    try:
        out = subprocess.run(
            [make, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return make if out.startswith("GNU Make") else None


pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="the Makefile backend recipe is POSIX sh; Windows builds through make.ps1",
)


def _dev_install_line(allow_source_builds: str | None) -> str:
    make = _gnu_make()
    if make is None:
        pytest.skip("GNU make is not installed")
    env = dict(os.environ)
    env.pop("MAKEFLAGS", None)
    env.pop("MFLAGS", None)
    env.pop("KIROCREW_ALLOW_SOURCE_BUILDS", None)
    if allow_source_builds is not None:
        env["KIROCREW_ALLOW_SOURCE_BUILDS"] = allow_source_builds
    proc = subprocess.run(
        [make, "--no-print-directory", "-n", "-C", str(REPO), "backend"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = [line for line in proc.stdout.splitlines() if '-e ".[dev]"' in line]
    assert len(lines) == 1, proc.stdout
    return lines[0]


@pytest.mark.parametrize("value", [None, "0", "true", "1 ", " 1", "1 1"])
def test_dev_install_is_wheels_only_by_default(value):
    line = _dev_install_line(value)

    assert 'install --only-binary :all: -e ".[dev]"' in line, line
    assert "--prefer-binary" not in line, line


def test_allow_source_builds_restores_the_compile_fallback():
    line = _dev_install_line("1")

    assert 'install --prefer-binary -e ".[dev]"' in line, line
    assert "--only-binary" not in line, line
