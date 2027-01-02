"""A ``.venv`` with no pip is completed in place, never reused as is or deleted.

Debian and Ubuntu ship python3 without ensurepip. ``python3 -m venv`` there writes
``bin/python``, then fails and leaves the directory behind. The source installers and
``make backend`` accepted any venv with a new enough ``bin/python``, so every re-run
died on the missing ``bin/pip``, even after the person installed ``python3.X-venv``.

These tests run the real venv step of each installer, and the real ``make backend``
recipe, against a stand-in python that fails the way Debian's does until a flag file
says the package is installed.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO = Path(__file__).resolve().parents[1]
APT_REMEDY = "sudo apt-get install -y python%d.%d-venv" % sys.version_info[:2]

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="POSIX shell installers; Windows builds through make.ps1"
)

# Installer -> the line its venv step ends before.
_VENV_STEP_END = {
    "install.sh": 'info "Installing Python package…"',
    "minimal_install.sh": '"$_venv/bin/pip" install',
    "cloud-install.sh": '"$_venv/bin/pip" install',
    "setup.sh": '"$_venv/bin/pip" install',
}
_ENTRY_POINTS = [*_VENV_STEP_END, "make backend"]

# The only host tools on PATH, so a host apt-get is never seen. Looked up on the
# system default path, so a developer's own PATH changes nothing.
_TOOLS = ("bash", "sh", "cat", "chmod", "cp", "dirname", "find", "mkdir", "rm")

_FAKE_PYTHON = """#!/bin/sh
echo "$*" >> {log}
add_pip() {{ printf '#!/bin/sh\\nexit 0\\n' > "$1/pip"; chmod +x "$1/pip"; }}
case "$*" in
  "-m venv "*)
    mkdir -p "$3/bin" && cp "$0" "$3/bin/python" || exit 1
    [ -e {package} ] || {{ echo "ensurepip is not available" >&2; exit 1; }}
    add_pip "$3/bin" ;;
  "-m ensurepip "*"--default-pip"*)
    [ -e {package} ] || {{ echo "No module named ensurepip" >&2; exit 1; }}
    [ -e "$(dirname "$0")/../pip-module" ] || add_pip "$(dirname "$0")" ;;
  "-m pip install --force-reinstall "*) add_pip "$(dirname "$0")" ;;
  "-c import ensurepip"*) [ -e {package} ] ;;
  *) exec {real} "$@" ;;
esac
"""


@dataclass
class Host:
    root: Path
    entry: str

    @property
    def venv(self) -> Path:
        return self.root / ".venv"

    @property
    def python(self) -> Path:
        return self.root / "fake-python"

    def install_venv_package(self) -> None:
        (self.root / "package").touch()

    def python_calls(self) -> list[str]:
        """Every ``-m`` module the stand-in was asked to run."""
        lines = (self.root / "python.log").read_text(encoding="utf-8").splitlines()
        return [line.split()[1] for line in lines if line.startswith("-m ")]

    def run(self) -> tuple[bool, str]:
        """Run the entry point's venv step: (it finished with a usable pip, output)."""
        if self.entry == "make backend":
            argv = ["make", "-f", str(REPO / "Makefile"), "backend", f"PY={self.python}"]
        else:
            argv = ["bash", "-c", self._script()]
        proc = subprocess.run(
            argv,
            cwd=self.root,
            env={"PATH": str(self.root / "bin"), "HOME": str(self.root)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        ok = proc.returncode == 0 and (self.venv / "bin" / "pip").exists()
        return ok, proc.stdout + proc.stderr

    def _script(self) -> str:
        text = (REPO / self.entry).read_text(encoding="utf-8")
        start = text.index('_KC_PREV_UMASK="$(umask)"')
        step = text[start : text.index(_VENV_STEP_END[self.entry], start)]
        helper = REPO / "scripts" / "lib" / "venv-with-pip.sh"
        return "\n".join(
            [
                "set -uo pipefail" if self.entry == "setup.sh" else "set -euo pipefail",
                'info() { echo "$1"; }; ok() { echo "$1"; }; warn() { echo "$1"; }',
                'die() { echo "$1"; exit 1; }',
                f"[ ! -f {shlex.quote(str(helper))} ] || . {shlex.quote(str(helper))}",
                f"_venv={shlex.quote(str(self.venv))}",
                f"_py={shlex.quote(str(self.python))}; PY=$_py",
                step,
            ]
        )


@pytest.fixture(params=_ENTRY_POINTS)
def host(request, tmp_path: Path, umask_022) -> Host:
    """A Debian-like host (apt-get, python without ensurepip) and a source tree."""
    tools = _TOOLS
    if request.param == "make backend":
        if shutil.which("make", path=os.defpath) is None:
            pytest.skip("GNU make is not installed")
        tools = (*_TOOLS, "make")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in tools:
        found = shutil.which(tool, path=os.defpath)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    (bin_dir / "apt-get").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (bin_dir / "apt-get").chmod(0o755)

    (tmp_path / "ensure-python.sh").write_text("exit 0\n", encoding="utf-8")
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "resign-macos-libs.sh").write_text("exit 0\n", encoding="utf-8")
    (tmp_path / "scripts").symlink_to(REPO / "scripts")

    made = Host(tmp_path, request.param)
    (tmp_path / "python.log").touch()
    made.python.write_text(
        _FAKE_PYTHON.format(
            log=shlex.quote(str(tmp_path / "python.log")),
            package=shlex.quote(str(tmp_path / "package")),
            real=shlex.quote(sys.executable),
        ),
        encoding="utf-8",
    )
    made.python.chmod(0o755)
    return made


def test_a_rerun_finishes_once_the_missing_package_is_installed(host: Host) -> None:
    for _ in range(2):  # the second run meets the venv the first one left behind
        ok, out = host.run()
        assert not ok, out
        assert APT_REMEDY in out
        assert "virtualenv" not in out

    host.install_venv_package()
    ok, out = host.run()

    assert ok, out


def test_a_venv_without_pip_keeps_its_packages(host: Host) -> None:
    """``uv venv`` makes healthy venvs without pip, so rebuilding would lose packages."""
    host.install_venv_package()
    (host.venv / "bin").mkdir(parents=True)
    shutil.copy2(host.python, host.venv / "bin" / "python")
    theirs = host.venv / "theirs.py"
    theirs.write_text("kept\n", encoding="utf-8")

    ok, out = host.run()

    assert ok, out
    assert theirs.read_text(encoding="utf-8") == "kept\n"
    assert host.python_calls() == ["ensurepip"]


def test_a_pip_module_without_its_script_is_completed(host: Host) -> None:
    """An interrupted ``-m venv`` leaves this, and ensurepip alone does nothing for it."""
    host.install_venv_package()
    (host.venv / "bin").mkdir(parents=True)
    shutil.copy2(host.python, host.venv / "bin" / "python")
    (host.venv / "pip-module").touch()

    ok, out = host.run()

    assert ok, out


def test_a_venv_with_pip_is_left_alone(host: Host) -> None:
    host.install_venv_package()
    assert host.run()[0]
    (host.root / "python.log").write_text("", encoding="utf-8")

    ok, out = host.run()

    assert ok, out
    assert host.python_calls() == []


def test_no_apt_advice_without_apt(host: Host) -> None:
    (host.root / "bin" / "apt-get").unlink()

    ok, out = host.run()

    assert not ok, out
    assert "apt-get" not in out
    assert "virtualenv" not in out
