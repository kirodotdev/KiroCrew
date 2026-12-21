"""An interpreter the dynamic loader starts runs a limited spawn to the end.

A runtime that starts Python as ``ld-linux-x86-64.so.2 --library-path ... python`` runs
the loader as its program, so ``/proc/self/exe`` names the loader
(``supervised_tree._runs_under_a_loader``). This module starts one such interpreter, from
a module-scoped fixture, and has it run ``sandbox.run_limited`` through its real code.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from kiro_crew import supervised_tree
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The one child interpreter this module starts; its own worker group keeps it apart from
# the other modules that start interpreters.
pytestmark = pytest.mark.xdist_group(name="loader_started_interpreter")

#: The glibc loader of each architecture, by ``os.uname().machine``: the one that can
#: load this host's own interpreter.
_NATIVE_LOADER = {
    "x86_64": "/lib64/ld-linux-x86-64.so.2",
    "aarch64": "/lib/ld-linux-aarch64.so.1",
}.get(os.uname().machine if hasattr(os, "uname") else "", "")


def _is_elf(path: str) -> bool:
    """Whether *path* is an ELF program the loader can run, not a start script."""
    try:
        with open(path, "rb") as program:
            return program.read(4) == b"\x7fELF"
    except OSError:
        return False


_CODE = (
    "import sys\n"
    "from kiro_crew import sandbox, supervised_tree\n"
    "done = sandbox.run_limited(['/bin/sh', '-c', 'echo started'],"
    " env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)\n"
    "print(done.returncode, done.stdout.strip(), done.stderr.strip())\n"
    "import os\n"
    "print(supervised_tree.supervisor_interpreter() == os.path.realpath(sys.executable))\n"
)


def _base_interpreter() -> str:
    """The interpreter of the runtime itself, never a virtual environment's copy.

    A ``venv --copies`` copy sits beside ``pyvenv.cfg``, which the starts reject on
    purpose, so the fixture starts the runtime the environment was made from.
    """
    return os.path.realpath(getattr(sys, "_base_executable", "") or sys.executable)


@pytest.fixture(scope="module")
def loader_started(tmp_path_factory: pytest.TempPathFactory) -> subprocess.CompletedProcess[str]:
    """One interpreter the loader starts, run once for the whole module."""
    if (
        sys.platform != "linux"
        or not os.path.exists(_NATIVE_LOADER)
        or not _is_elf(_base_interpreter())
        or os.path.exists(
            os.path.join(os.path.dirname(os.path.dirname(_base_interpreter())), "pyvenv.cfg")
        )
    ):
        pytest.skip("needs this architecture's glibc Linux dynamic loader and an ELF interpreter")
    home = tmp_path_factory.mktemp("loader-home")
    src = os.path.dirname(os.path.dirname(supervised_tree.__file__))
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "PYTHONPATH": os.pathsep.join([src, *(path for path in sys.path if path)]),
    }
    return subprocess.run(  # noqa: S603 - fixed argv, test-local
        [_NATIVE_LOADER, _base_interpreter(), "-B", "-c", _CODE],
        env=env,
        cwd=home,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


def test_a_limited_spawn_starts_when_the_interpreter_runs_under_the_loader(
    loader_started: subprocess.CompletedProcess[str],
) -> None:
    lines = loader_started.stdout.splitlines()
    assert lines and lines[0].startswith("0 started"), (
        loader_started.stdout,
        loader_started.stderr,
    )
    assert loader_started.returncode == 0, loader_started.stderr


def test_the_starts_take_the_resolved_sys_executable_under_the_loader(
    loader_started: subprocess.CompletedProcess[str],
) -> None:
    assert loader_started.stdout.splitlines()[-1:] == ["True"], loader_started.stdout
