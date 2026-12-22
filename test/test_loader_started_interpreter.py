"""A runtime the dynamic loader starts with its own library path starts its helpers too.

A runtime that starts Python as ``ld-linux-x86-64.so.2 --library-path <libs> python``
runs the loader as its program, so ``/proc/self/exe`` names the loader
(``supervised_tree._runs_under_a_loader``), and it can keep a shared library its
interpreter needs only in ``<libs>``. The module-scoped fixture builds such a runtime
under a temporary folder from this host's own interpreter, without root or new tools: a
copy of the interpreter whose first shared library other than the C library is renamed,
in the copy's ``DT_NEEDED``, to a name only ``<libs>`` holds, so the copy starts only
as ``<loader> --library-path <libs> <copy>``; its standard library is folders of its
own, at this runtime's ``sys.platlibdir`` beside the copy's ``bin``, whose files link to
this runtime's own, and the module skips unless the copy, started once with ``-B``,
reads them. The farm's ``bin/python3.X`` is a symlink to the copy, as in a package
cache. One interpreter started that way runs a limited spawn through the spawn shim, a
supervised tree, and the namespace probe, through their real code.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from kiro_crew import sandbox_probe, supervised_tree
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

#: Shared libraries the copy keeps by their own names: the C library and the loader's
#: family, which every other library needs too.
_KEPT_LIBRARIES = ("libc.so", "libm.so", "libpthread.so", "libdl.so", "librt.so", "ld-linux")


def _is_elf(path: str) -> bool:
    """Whether *path* is an ELF program the loader can run, not a start script."""
    try:
        with open(path, "rb") as program:
            return program.read(4) == b"\x7fELF"
    except OSError:
        return False


def _base_interpreter() -> str:
    """The interpreter of the runtime itself, never a virtual environment's copy.

    A ``venv --copies`` copy sits beside ``pyvenv.cfg``, which the starts reject on
    purpose, so the fixture starts the runtime the environment was made from.
    """
    return os.path.realpath(getattr(sys, "_base_executable", "") or sys.executable)


def _renamable_library(interpreter: str) -> tuple[str, str] | None:
    """``(name, file)`` of a shared library *interpreter* needs, other than the C library's.

    Read once with ``ldd``; ``None`` for a statically linked interpreter or no ``ldd``.
    """
    ldd = shutil.which("ldd", path="/usr/bin:/bin")
    if not ldd:
        return None
    done = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [ldd, interpreter],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    for line in done.stdout.splitlines():
        name, arrow, rest = line.strip().partition(" => ")
        target = rest.split(" (", 1)[0]
        if arrow and name.startswith("lib") and os.path.isabs(target):
            if not name.startswith(_KEPT_LIBRARIES):
                return name, target
    return None


def _renamed(name: str) -> str:
    """*name* with its stem replaced, same length, so no library on the host has it."""
    stem, dot, version = name.partition(".so")
    return "lib" + "q" * (len(stem) - 3) + dot + version


def _farm(root: Path) -> tuple[Path, Path] | str:
    """Build the farm under *root*: ``(farm's bin/python3.X, farm lib folder)``, or why not."""
    interpreter = _base_interpreter()
    library = _renamable_library(interpreter)
    if library is None:
        return "the interpreter links no shared library but the C library's (ldd found none)"
    name, target = library
    needed = b"\0" + name.encode() + b"\0"
    data = Path(interpreter).read_bytes()
    if needed not in data:
        return f"{name} is not a DT_NEEDED name of the interpreter"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    cache = root / "cache"
    copy = cache / "bin" / version
    copy.parent.mkdir(parents=True)
    copy.write_bytes(data.replace(needed, b"\0" + _renamed(name).encode() + b"\0"))
    copy.chmod(0o755)
    # Folders made here, never with the host folder's mode, so a bytecode file a helper
    # writes and pytest's clean-up both stay under *root*. They sit where the copy looks
    # for its standard library, ``<prefix>/<platlibdir>/python3.X``.
    stdlib = sysconfig.get_paths()["stdlib"]
    for folder, _subfolders, files in os.walk(stdlib, followlinks=True):
        mirror = cache / sys.platlibdir / version / os.path.relpath(folder, stdlib)
        mirror.mkdir(parents=True, exist_ok=True)
        for entry in files:
            (mirror / entry).symlink_to(os.path.join(folder, entry))
    farm = root / "farm"
    (farm / "lib").mkdir(parents=True)
    shutil.copyfile(target, farm / "lib" / _renamed(name))
    (farm / "bin").mkdir()
    (farm / "bin" / version).symlink_to(copy)
    return farm / "bin" / version, farm / "lib"


_CODE = r"""
import json, os, sys, tempfile
from kiro_crew import sandbox, sandbox_probe, supervised_tree
out = {}
done = sandbox.run_limited(['/bin/sh', '-c', 'echo started'], env={'PATH': '/usr/bin:/bin'},
                           capture_output=True, text=True)
out['limited'] = [done.returncode, done.stdout.strip(), done.stderr.strip()]
out['supervised'] = None
if supervised_tree.can_stop_a_tree():
    with tempfile.TemporaryFile() as log:
        proc, write_end = supervised_tree.spawn_supervised(
            ['/bin/echo', 'supervised'], env={'PATH': '/usr/bin:/bin'}, pass_fds=(), log=log)
        try:
            code = proc.wait()
        finally:
            os.close(write_end)
        log.seek(0)
        out['supervised'] = [code, log.read().decode('utf-8', 'replace').strip()]
out['probe'] = list(sandbox_probe._probe_unshare_once())
prefix = getattr(supervised_tree, 'supervisor_interpreter_prefix', None)
out['self_head'] = prefix() if prefix else None
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def loader_started(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """One interpreter the loader starts from the farm, run once for the whole module."""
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
    root = tmp_path_factory.mktemp("loader-farm")
    if os.statvfs(root).f_flag & os.ST_NOEXEC:
        pytest.skip("cannot run the farm's copy: the temporary folder is on a noexec mount")
    built = _farm(root)
    if isinstance(built, str):
        pytest.skip(f"cannot build a runtime that needs --library-path: {built}")
    program, libs = built
    alone = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [str(program), "-I", "-S", "-c", "pass"],
        cwd=home,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert alone.returncode != 0, "the copy started without the loader's library path"
    # The helpers start the resolved copy; one that misses the farm's standard library
    # would read the host's and could write bytecode there, so none starts.
    started = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [
            _NATIVE_LOADER,
            "--library-path",
            str(libs),
            os.path.realpath(program),
            "-I",
            "-S",
            "-B",
            "-c",
            "import sys; print(sys.prefix)",
        ],
        env={"PATH": "/usr/bin:/bin"},
        cwd=home,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert started.returncode == 0, (started.stdout, started.stderr)
    prefix = started.stdout.strip()
    if os.path.realpath(prefix) != os.path.realpath(root / "cache"):
        pytest.skip(f"the farm's copy does not read the farm's standard library: {prefix!r}")
    src = os.path.dirname(os.path.dirname(supervised_tree.__file__))
    stdlib = os.path.realpath(sysconfig.get_paths()["stdlib"])
    # The site folders this run imports from, never the standard library's own folders,
    # which would hide the copy's own from the child.
    site = [
        path
        for path in sys.path
        if path
        and not os.path.realpath(path).startswith(stdlib + os.sep)
        and os.path.realpath(path) != stdlib
        and not path.endswith(".zip")
    ]
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "PYTHONPATH": os.pathsep.join([src, *site]),
    }
    done = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [_NATIVE_LOADER, "--library-path", str(libs), str(program), "-B", "-c", _CODE],
        env=env,
        cwd=home,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0 and done.stdout.strip(), (done.stdout, done.stderr)
    result = json.loads(done.stdout.strip().splitlines()[-1])
    result["libs"] = str(libs)
    result["copy"] = os.path.realpath(program)
    return result


def test_a_limited_spawn_starts_through_the_shim(loader_started: dict) -> None:
    assert loader_started["limited"][:2] == [0, "started"], loader_started


@pytest.mark.skipif(
    not supervised_tree.can_stop_a_tree(), reason="a supervised tree needs Linux pidfd support"
)
def test_a_supervised_tree_starts(loader_started: dict) -> None:
    assert loader_started["supervised"] == [0, "supervised"], loader_started


def test_the_namespace_probe_child_reports(loader_started: dict) -> None:
    """The probe child started and answered its first step; a host that refuses user
    namespaces still reports a refusal reason here, never a silent child."""
    reason = loader_started["probe"][2]
    assert f"no {sandbox_probe._PROBE_STEP_NEWUSER} result" not in reason, loader_started


def test_the_self_execd_starts_take_the_loader_start(loader_started: dict) -> None:
    assert loader_started["self_head"] == [
        "/proc/self/exe",
        "--library-path",
        loader_started["libs"],
        loader_started["copy"],
    ]
