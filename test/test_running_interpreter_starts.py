"""The interpreters a sandboxed spawn starts outside the sandbox run the program the gateway runs.

The namespace sandbox launcher, the spawn shim in front of every limited spawn, the
namespace probe, the kiro-cli supervisors and the app SDK's sandboxed-child supervisor each
start a Python interpreter outside the agent's sandbox, with the standard library only
(``-I -S``, so no ``.pth`` file of a site folder runs). In a virtual environment the account
owns, ``sys.executable`` is the environment's ``bin/python``, and ``pyvenv.cfg``'s
``home`` names the folder that interpreter takes its standard library from; the sandbox
leaves both writable (``sandbox_tiers.install_root_targets_for``). On Linux each start
takes the program this process runs instead: ``supervised_tree.supervisor_interpreter``
(``/proc/self/exe``) where this process execs the start itself, and
``supervised_tree.running_interpreter_path`` (that program by its own path) for the
launcher, which ``env``, ``systemd-run`` or a supervisor execs in turn.

The real-process cases point this process's ``sys.executable`` at an environment whose
``bin/python`` is a file that writes a marker, or whose ``pyvenv.cfg`` names a standard
library that writes one, show the file is live, start each interpreter through its real
code and read the marker. A child gateway in an environment of a runtime copy the test
owns, whose site folders and the environment's each hold a ``.pth`` file that writes a
marker, makes each supervisor start. Where there is no ``/proc/self/exe`` every start keeps
``sys.executable``. When the runtime a gateway runs from is replaced under it, the path
the kernel gives names another file, and a child gateway started from a copy of
the runtime the test owns shows the launcher and the probe then start the gateway's own
program as ``/proc/<pid>/exe``, never the environment's ``bin/python``.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from kiro_crew import kiro_prerequisite, sandbox, supervised_tree
from kiro_crew.acp.install_removed import is_own_install_removed
from kiro_crew.session_pid import (
    _argv_tokens,
    _cmdline_names_a_harness,
    _sandbox_launcher_wrapped_argv,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Every real case starts its own interpreter tree; one worker runs them in turn.
pytestmark = pytest.mark.xdist_group(name="running_interpreter_starts")

names_the_running_program = pytest.mark.skipif(
    supervised_tree.supervisor_interpreter() != "/proc/self/exe",
    reason="only Linux names the program a process runs, at /proc/self/exe, and only "
    "where that program is the interpreter rather than the dynamic loader",
)
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX spawns only")

_ENV = {"PATH": "/usr/bin:/bin"}


def _venv(root: Path, program: Path | None = None, *, copies: bool = False) -> Path:
    """A virtual environment of *program* (this interpreter by default) under *root*;
    its ``bin/python``, a copy of the interpreter when *copies* is set and a symlink to
    it otherwise."""
    venv = root / "venv"
    layout = ["--copies"] if copies else []
    subprocess.run(  # noqa: S603 - fixed argv, test-local
        [str(program or sys.executable), "-I", "-m", "venv", "--without-pip", *layout, str(venv)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    if copies:
        # ``venv`` copies the executable alone, and a build that loads ``libpython``
        # from ``$ORIGIN/../lib`` starts only with the library in the environment's
        # ``lib``.
        _link_shared_libpython(venv / "lib")
    return venv / "bin" / "python"


def _link_shared_libpython(lib: Path) -> None:
    """Link this runtime's shared ``libpython``, if it has one, into *lib*."""
    libdir = Path(sysconfig.get_config_var("LIBDIR") or sys.base_prefix)
    lib.mkdir(exist_ok=True)
    for shared in libdir.glob("libpython*"):
        link = lib / shared.name
        if not os.path.lexists(link):
            link.symlink_to(shared)


def _mirror_standard_library(library: Path) -> None:
    """This runtime's standard library at *library*: folders of its own, each file a link
    to the original, so the bytecode a start writes, even over a linked cache file, lands
    under *library*. The top-level site folders are left out, so the copy's are its own."""
    stdlib = sysconfig.get_path("stdlib")
    for folder, subfolders, files in os.walk(stdlib, followlinks=True):
        if folder == stdlib:
            subfolders[:] = [d for d in subfolders if d not in ("site-packages", "dist-packages")]
        mirror = library / os.path.relpath(folder, stdlib)
        mirror.mkdir(parents=True, exist_ok=True)
        for name in files:
            (mirror / name).symlink_to(os.path.join(folder, name))


def _marker_program(marker: Path) -> str:
    """A program that writes its arguments to *marker* and fails."""
    return f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{marker}'\nexit 3\n"


def _put_a_program_at(python: Path, marker: Path) -> None:
    """Replace the environment's ``bin/python`` with a file that writes *marker*."""
    python.unlink()
    python.write_text(_marker_program(marker), encoding="utf-8")
    python.chmod(0o755)


def _name_a_marked_standard_library(python: Path, home: Path, marker: Path) -> None:
    """Point the environment's ``pyvenv.cfg`` ``home`` at a copy of this runtime's
    standard library whose ``encodings`` package, which every interpreter imports as it
    starts, writes *marker* first."""
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    stdlib = Path(sysconfig.get_path("stdlib"))
    library = home / sys.platlibdir / version
    library.mkdir(parents=True)
    for entry in stdlib.iterdir():
        if entry.name not in ("encodings", "__pycache__"):
            (library / entry.name).symlink_to(entry)
    encodings = library / "encodings"
    encodings.mkdir()
    for entry in (stdlib / "encodings").iterdir():
        if entry.name not in ("__init__.py", "__pycache__"):
            (encodings / entry.name).symlink_to(entry)
    source = (stdlib / "encodings" / "__init__.py").read_text(encoding="utf-8")
    (encodings / "__init__.py").write_text(
        "import posix\n"
        f"posix.close(posix.open({str(marker)!r}, posix.O_WRONLY | posix.O_CREAT, 0o600))\n"
        + source,
        encoding="utf-8",
    )
    (home / "bin").mkdir()
    cfg = python.parent.parent / "pyvenv.cfg"
    lines = cfg.read_text(encoding="utf-8").splitlines()
    named = [f"home = {home / 'bin'}" if line.startswith("home") else line for line in lines]
    cfg.write_text("\n".join(named) + "\n", encoding="utf-8")


@pytest.fixture(params=["bin-python", "pyvenv-home"])
def planted(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``sys.executable`` at an environment whose interpreter writes a marker; the marker.

    The marker is shown live first: the environment's own interpreter, started as these
    starts are, writes it.
    """
    marker = tmp_path / "planted-ran"
    if request.param == "bin-python":
        python = _venv(tmp_path)
        _put_a_program_at(python, marker)
    else:
        # A copied interpreter takes the folder ``home`` names on every build. A
        # symlinked one built by python-build-standalone (uv, mise, rye) finds the
        # library from the binary the link resolves to, so a ``home`` line would not
        # move it.
        python = _venv(tmp_path, copies=True)
        _name_a_marked_standard_library(python, tmp_path / "home", marker)
    subprocess.run(  # noqa: S603 - fixed argv, test-local
        [str(python), "-I", "-S", "-c", "pass"],
        env=_ENV,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert marker.exists(), "the planted interpreter did not run"
    marker.unlink()
    monkeypatch.setattr(sys, "executable", str(python))
    # A shim prefix built before the patch would still name the earlier interpreter.
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    return marker


def _never_ran(marker: Path) -> None:
    assert not marker.exists(), marker.read_text(encoding="utf-8", errors="replace")


@pytest.fixture
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home of its own, so the launcher's run folder and plan touch no real one."""
    home = (tmp_path / "crew").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@names_the_running_program
def test_the_sandbox_launcher_never_runs_the_environments_interpreter(planted, data_home) -> None:
    argv = sandbox.namespace_argv(["/bin/sh", "-c", "echo launched"], "standard")
    try:
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        # Another program execs the launcher in turn, as ``systemd-run --scope`` does:
        # ``/proc/self/exe`` would name that program, so the launcher must not use it.
        done = subprocess.run(  # noqa: S603 - the launcher's own argv, test-local
            ["/usr/bin/env", *argv],
            cwd=data_home,
            env=env,
            capture_output=True,
            encoding="utf-8",
            text=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    finally:
        os.unlink(sandbox._launcher_script_of(argv))
    _never_ran(planted)
    # The launcher itself ran: it started the command, or refused a host that cannot
    # build its namespaces with its own exit line.
    assert "launched" in done.stdout or sandbox.launcher_exit_line(done.stderr), done.stderr
    assert argv[0] == supervised_tree.running_interpreter_path() != sys.executable


@names_the_running_program
def test_the_reclaim_gate_recognises_the_launcher_it_builds(planted, data_home) -> None:
    argv = sandbox.namespace_argv(["/usr/local/bin/kiro-cli", "acp"], "standard")
    try:
        assert os.path.basename(argv[0]).startswith("python")
        cmdline = b"\x00".join(os.fsencode(token) for token in argv)
        assert _cmdline_names_a_harness(cmdline) is True
    finally:
        os.unlink(sandbox._launcher_script_of(argv))


@names_the_running_program
def test_the_spawn_shim_never_runs_the_environments_interpreter(planted) -> None:
    done = sandbox.run_limited(
        ["/bin/sh", "-c", "echo limited"],
        env=_ENV,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    _never_ran(planted)
    assert (done.returncode, done.stdout) == (0, b"limited\n")


@names_the_running_program
def test_the_namespace_probe_never_runs_the_environments_interpreter(planted) -> None:
    verdict = sandbox._probe_unshare_via_spawn()
    _never_ran(planted)
    assert verdict is not None


@names_the_running_program
@pytest.mark.skipif(
    not supervised_tree.can_stop_a_tree(),
    reason="the one-shot supervisor runs only where it can reap, with a Linux pidfd",
)
def test_a_one_shot_kiro_cli_supervisor_never_runs_the_environments_interpreter(planted) -> None:
    async def run() -> tuple[int | None, bytes]:
        proc = await kiro_prerequisite.spawn_supervised_oneshot(
            ["/bin/sh", "-c", "echo supervised"],
            env=_ENV,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), FALLBACK_TIMEOUT_SECS)
        return proc.returncode, out

    result = asyncio.run(run())
    _never_ran(planted)
    assert result == (0, b"supervised\n")


@names_the_running_program
def test_the_kiro_cli_probe_supervisor_never_runs_the_environments_interpreter(
    planted, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unwrapped(argv, *, env, **_kwargs):
        # The sandbox wrap is the launcher's own case above; this one starts the
        # supervisor around the command as given.
        return list(argv), env, None

    monkeypatch.setattr(kiro_prerequisite, "_prepare_sandboxed_spawn", unwrapped)
    result = asyncio.run(
        kiro_prerequisite._run_process(
            "/bin/sh", ["-c", "echo probed"], env=_ENV, timeout_secs=FALLBACK_TIMEOUT_SECS
        )
    )
    _never_ran(planted)
    assert (result.ok, result.output.strip()) == (True, "probed"), result


@names_the_running_program
def test_on_linux_the_path_is_the_program_this_process_runs() -> None:
    path = supervised_tree.running_interpreter_path()
    assert path == os.readlink("/proc/self/exe")
    assert os.path.samefile(path, sys.executable)


@names_the_running_program
@pytest.mark.parametrize("failure", ["a relative path", "another file", "unreadable"])
def test_a_path_that_names_another_file_takes_this_process_by_pid(
    failure: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The runtime was replaced or removed since this process started, so the path the
    kernel gives names another file or none: the start takes this process's own program
    by its pid, never the path this process was started from."""
    other = tmp_path / "python3"
    other.write_bytes(b"")
    readlink = os.readlink

    def replaced(path, *args, **kwargs):
        if path != "/proc/self/exe":
            return readlink(path, *args, **kwargs)
        if failure == "unreadable":
            raise OSError(errno.EACCES, os.strerror(errno.EACCES), path)
        return "python3" if failure == "a relative path" else str(other)

    monkeypatch.setattr(supervised_tree.os, "readlink", replaced)
    path = supervised_tree.running_interpreter_path()
    assert path == f"/proc/{os.getpid()}/exe"
    assert path != sys.executable
    assert os.path.samefile(path, "/proc/self/exe")


@names_the_running_program
def test_the_reclaim_gate_recognises_the_launcher_started_by_pid(
    monkeypatch: pytest.MonkeyPatch, data_home: Path
) -> None:
    """The argv the wrap builds once the path names another file is still the launcher."""
    readlink = os.readlink

    def deleted(path, *args, **kwargs):
        if path == "/proc/self/exe":
            return f"{readlink(path)} (deleted)"
        return readlink(path, *args, **kwargs)

    monkeypatch.setattr(supervised_tree.os, "readlink", deleted)
    argv = sandbox.namespace_argv(["/usr/local/bin/kiro-cli", "acp"], "standard")
    try:
        assert argv[0] == f"/proc/{os.getpid()}/exe"
        cmdline = b"\x00".join(os.fsencode(token) for token in argv)
        assert _cmdline_names_a_harness(cmdline) is True
    finally:
        os.unlink(sandbox._launcher_script_of(argv))


def _private_runtime(root: Path) -> tuple[Path, Path]:
    """A copy of this runtime's program the test owns, and a second copy beside it.

    Its standard library (with ``lib-dynload``, file by file in folders of its own) and
    any shared ``libpython`` are linked where CPython looks for them from the program's
    folder, so the copy starts as the original does and writes its bytecode under *root*.
    The second copy is what replaces the first under a running process.
    """
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    runtime = root / "runtime"
    (runtime / "bin").mkdir(parents=True)
    program = runtime / "bin" / version
    shutil.copy2(os.path.realpath("/proc/self/exe"), program)
    _mirror_standard_library(runtime / sys.platlibdir / version)
    _link_shared_libpython(runtime / "lib")
    fresh = runtime / "bin" / f"{version}.fresh"
    shutil.copy2(program, fresh)
    return program, fresh


# A gateway running in a virtual environment of the runtime, whose runtime file a package
# upgrade replaces with a new copy while it runs, and whose ``bin/python`` is then a
# program that writes the marker. It builds and runs one start through Kiro Crew's own
# code and prints what it saw. Arguments: the parent's ``sys.path``, the runtime file,
# its replacement, the marker program, which start, and the bound on that start.
_REPLACED_RUNTIME_GATEWAY = r"""
import json, os, subprocess, sys
paths, runtime, fresh, program, start, bound = sys.argv[1:7]
sys.path[:0] = json.loads(paths)
from kiro_crew import sandbox, supervised_tree

seen = {"pid": os.getpid(), "before": supervised_tree.running_interpreter_path()}
os.replace(fresh, runtime)
os.unlink(sys.executable)
with open(sys.executable, "w", encoding="utf-8") as handle:
    handle.write(program)
os.chmod(sys.executable, 0o755)
seen["exe"] = os.readlink("/proc/self/exe")
if start == "launcher":
    argv = sandbox.namespace_argv(["/bin/sh", "-c", "echo launched"], "standard")
    try:
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        done = subprocess.run(
            ["/usr/bin/env", *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=float(bound),
        )
    finally:
        os.unlink(sandbox._launcher_script_of(argv))
    seen.update(argv=argv, stdout=done.stdout, stderr=done.stderr)
    seen["exit_line"] = sandbox.launcher_exit_line(done.stderr)
else:
    seen["verdict"] = sandbox._probe_unshare_via_spawn()
print(json.dumps(seen))
"""


@names_the_running_program
@pytest.mark.parametrize("start", ["launcher", "probe"])
def test_a_runtime_replaced_under_the_gateway_never_runs_the_environments_interpreter(
    start: str, tmp_path: Path, data_home: Path
) -> None:
    """A package upgrade replaced the runtime under a running gateway, so the path the
    kernel gives for its program reads ``<path> (deleted)``, and the environment's
    ``bin/python`` is a program that writes the marker: the launcher, exec'd by ``env``,
    and the probe start the gateway's own program by its pid and do their work."""
    program, fresh = _private_runtime(tmp_path)
    python = _venv(tmp_path, program)
    marker = tmp_path / "planted-ran"
    done = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [
            str(python),
            "-I",
            "-B",
            "-c",
            _REPLACED_RUNTIME_GATEWAY,
            json.dumps(sys.path),
            str(program),
            str(fresh),
            _marker_program(marker),
            start,
            str(FALLBACK_TIMEOUT_SECS),
        ],
        cwd=data_home,
        env={k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"},
        capture_output=True,
        encoding="utf-8",
        text=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    _never_ran(marker)
    # The plant was live: the environment's interpreter, started as these starts are.
    subprocess.run(  # noqa: S603 - fixed argv, test-local
        [str(python), "-I", "-S", "-c", "pass"],
        env=_ENV,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert marker.exists(), "the planted interpreter did not run"
    # Before the replacement the path named the running file; after it, it does not.
    assert seen["before"] == os.path.realpath(program)
    assert seen["exe"] == f"{os.path.realpath(program)} (deleted)"
    if start == "probe":
        assert seen["verdict"] is not None
        return
    by_pid = f"/proc/{seen['pid']}/exe"
    assert seen["argv"][0] == by_pid
    # The launcher itself ran: it started the command, or refused a host that cannot
    # build its namespaces with its own exit line.
    assert "launched" in seen["stdout"] or seen["exit_line"], seen["stderr"]
    tokens = _argv_tokens(b"\x00".join(os.fsencode(token) for token in seen["argv"]))
    assert _sandbox_launcher_wrapped_argv(tokens) == [b"/bin/sh", b"-c", b"echo launched"]


def _site_marked_environment(root: Path, marker: Path) -> Path:
    """An environment of a copy of this runtime's program the test owns, where the copy's
    own site folders and the environment's each hold a ``.pth`` file that writes
    *marker*; the environment's ``bin/python``.

    Each plant is shown live first: that interpreter, started with ``-I`` and without
    ``-S``, writes the marker.
    """
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    runtime = root / "runtime"
    (runtime / "bin").mkdir(parents=True)
    program = runtime / "bin" / version
    shutil.copy2(os.path.realpath("/proc/self/exe"), program)
    _mirror_standard_library(runtime / sys.platlibdir / version)
    _link_shared_libpython(runtime / "lib")
    python = _venv(root, program)
    for interpreter, owner in ((program, runtime), (python, root / "venv")):
        folders = json.loads(
            subprocess.run(  # noqa: S603 - fixed argv, test-local
                [str(interpreter), "-I", "-c", _SITE_FOLDERS],
                env=_ENV,
                capture_output=True,
                encoding="utf-8",
                text=True,
                check=True,
                timeout=FALLBACK_TIMEOUT_SECS,
            ).stdout
        )
        own = [
            Path(f) for f in folders if Path(os.path.realpath(f)).is_relative_to(owner.resolve())
        ]
        assert own, folders
        for folder in own:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "zz_marker.pth").write_text(
                "import posix; "
                f"posix.close(posix.open({str(marker)!r}, posix.O_WRONLY | posix.O_CREAT, 0o600))\n",
                encoding="utf-8",
            )
        subprocess.run(  # noqa: S603 - fixed argv, test-local
            [str(interpreter), "-I", "-c", "pass"],
            env=_ENV,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert marker.exists(), f"the site folder of {interpreter} was not read"
        marker.unlink()
    return python


_SITE_FOLDERS = "import json, site; print(json.dumps(site.getsitepackages()))"

# A gateway running in that environment, started with ``-S`` so that its own start reads
# no site folder, that makes one supervisor start through Kiro Crew's own code, with the
# sandbox wrap stood in for (the launcher's own case is above), and prints the command's
# output. Arguments: the parent's ``sys.path``, which start, and the bound on it.
_SITE_MARKED_GATEWAY = r"""
import asyncio, json, sys
paths, start, bound = sys.argv[1:4]
sys.path[:0] = json.loads(paths)
from kiro_crew import kiro_prerequisite, sandbox
from kiro_crew.apps import sandboxed_child_host as host
from kiro_crew.apps.backend_sdk import children


class Rebound:
    def __init__(self, real, **overrides):
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(self._real, name)


async def unwrapped(argv, mode=None, *, env=None, **_options):
    return list(argv), dict(env or {}), None


async def run():
    env = {"PATH": "/usr/bin:/bin"}
    command = ["/bin/sh", "-c", "echo started"]
    if start == "one-shot":
        proc = await kiro_prerequisite.spawn_supervised_oneshot(
            command, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        return (await proc.communicate())[0].decode()
    if start == "probe":
        kiro_prerequisite._prepare_sandboxed_spawn = unwrapped
        result = await kiro_prerequisite._run_process(
            command[0], command[1:], env=env, timeout_secs=float(bound)
        )
        return result.output
    children.host = Rebound(host, denial_cause=lambda _name: None)
    children.sandbox = Rebound(sandbox, sandboxed_spawn_argv_async=unwrapped)
    child = await children.start_child(
        "site-app", command, source="app_context", env=env, stop_grace=0
    )
    return "".join([line.text + "\n" async for line in child])


print(json.dumps(asyncio.run(asyncio.wait_for(run(), float(bound)))))
"""

reaps_only = pytest.mark.skipif(
    not supervised_tree.can_stop_a_tree(),
    reason="this supervisor runs only where it can reap, with a Linux pidfd",
)


@names_the_running_program
@pytest.mark.parametrize(
    "start",
    [
        pytest.param("one-shot", marks=reaps_only),
        "probe",
        pytest.param("app-child", marks=reaps_only),
    ],
)
def test_no_supervisor_reads_a_site_folder_of_the_gateways_program(
    start: str, tmp_path: Path, data_home: Path
) -> None:
    """The runtime the gateway runs from and its environment each hold a ``.pth`` file
    that writes the marker: the kiro-cli one-shot and probe supervisors and the app
    SDK's sandboxed-child supervisor start with ``-I -S`` and write none."""
    marker = tmp_path / "site-read"
    python = _site_marked_environment(tmp_path, marker)
    done = subprocess.run(  # noqa: S603 - fixed argv, test-local
        [
            str(python),
            "-I",
            "-S",
            "-B",
            "-c",
            _SITE_MARKED_GATEWAY,
            json.dumps(sys.path),
            start,
            str(FALLBACK_TIMEOUT_SECS),
        ],
        cwd=data_home,
        env={k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"},
        capture_output=True,
        encoding="utf-8",
        text=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    _never_ran(marker)
    assert json.loads(done.stdout.strip().splitlines()[-1]).strip() == "started"


@posix_only
def test_without_proc_every_start_keeps_the_path_this_process_started_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, data_home: Path
) -> None:
    """macOS, and a Linux without ``/proc``, start ``sys.executable`` as before."""
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(tmp_path / "absent"))
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    assert supervised_tree.supervisor_interpreter() == sys.executable
    assert supervised_tree.running_interpreter_path() == sys.executable
    assert sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL)[0] == sys.executable
    argv = sandbox.namespace_argv(["/bin/sh", "-c", "true"], "standard")
    try:
        assert argv[0] == sys.executable
    finally:
        os.unlink(sandbox._launcher_script_of(argv))


@posix_only
@pytest.mark.parametrize(
    "loader",
    [
        "ld-linux-x86-64.so.2",
        "ld-linux-aarch64.so.1",
        "ld-musl-x86_64.so.1",
        "ld-2.26.so",
        "ld.so",
        "ld-linux-x86-64.so.2 (deleted)",
    ],
)
def test_under_a_dynamic_loader_every_start_keeps_the_path_this_process_started_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, loader: str
) -> None:
    """A runtime started as ``ld-linux... --library-path ... python`` runs the loader, so
    ``/proc/self/exe`` names it; the loader would read ``-I`` as the program to load,
    and the starts keep ``sys.executable`` instead. A loader an update replaced while
    the gateway runs is named with `` (deleted)`` after its path, and counts too. The
    path is resolved, so it names the interpreter file itself."""
    (tmp_path / loader).write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(tmp_path / loader)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    # A runtime the test owns, outside any virtual environment, so the result does not
    # hang on how the interpreter running pytest was installed.
    runtime = tmp_path / "runtime" / "bin" / "python3.12"
    runtime.parent.mkdir(parents=True)
    runtime.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(runtime))
    resolved = os.path.realpath(runtime)
    assert supervised_tree.supervisor_interpreter() == resolved
    assert supervised_tree.running_interpreter_path() == resolved
    assert sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL)[0] == resolved


@posix_only
def test_under_a_dynamic_loader_a_start_never_runs_the_environments_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Under a loader the starts resolve ``sys.executable``, so a virtual environment's
    ``bin/python`` symlink, which the sandbox can rewrite, is never what runs."""
    (tmp_path / "ld-linux-x86-64.so.2").write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(tmp_path / "ld-linux-x86-64.so.2")
    runtime = tmp_path / "runtime" / "python3.12"
    runtime.parent.mkdir()
    runtime.write_bytes(b"")
    venv_python = tmp_path / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(runtime)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(venv_python))
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    assert supervised_tree.supervisor_interpreter() == os.path.realpath(runtime)
    assert supervised_tree.running_interpreter_path() == os.path.realpath(runtime)
    assert sandbox.spawn_shim_argv(sandbox.RLIMIT_PROFILE_TOOL)[0] == os.path.realpath(runtime)


@posix_only
def test_under_a_dynamic_loader_a_copy_rejected_at_import_stays_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A copied environment interpreter rejected at import stays rejected after a
    sandboxed agent removes the environment's ``pyvenv.cfg``."""
    (tmp_path / "ld.so").write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(tmp_path / "ld.so")
    copy = tmp_path / "venv" / "bin" / "python"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"")
    cfg = tmp_path / "venv" / "pyvenv.cfg"
    cfg.write_text("home = /usr/bin\n", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(copy))
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    monkeypatch.setattr(
        supervised_tree,
        "_EXECUTABLE_AT_IMPORT",
        (str(copy), supervised_tree._trusted_resolved(str(copy))),
    )
    assert supervised_tree.supervisor_interpreter() == str(running)
    cfg.unlink()
    assert supervised_tree.supervisor_interpreter() == str(running)
    assert supervised_tree.running_interpreter_path() != os.path.realpath(copy)


@posix_only
def test_under_a_dynamic_loader_a_repointed_symlink_is_not_followed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The resolved path is the one read at import: a sandboxed agent that repoints the
    environment's ``bin/python`` afterwards does not choose what the next start runs."""
    (tmp_path / "ld.so").write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(tmp_path / "ld.so")
    runtime = tmp_path / "runtime" / "python3.12"
    runtime.parent.mkdir()
    runtime.write_bytes(b"")
    venv_python = tmp_path / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(runtime)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", str(venv_python))
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    monkeypatch.setattr(
        supervised_tree, "_EXECUTABLE_AT_IMPORT", (str(venv_python), os.path.realpath(runtime))
    )
    planted = tmp_path / "planted"
    planted.write_bytes(b"")
    venv_python.unlink()
    venv_python.symlink_to(planted)
    assert supervised_tree.supervisor_interpreter() == os.path.realpath(runtime)
    assert supervised_tree.running_interpreter_path() == os.path.realpath(runtime)


@posix_only
@pytest.mark.parametrize("case", ["copies", "empty"])
def test_under_a_dynamic_loader_with_no_trusted_path_a_start_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    """A copied environment interpreter, which the sandbox can replace, or an empty
    ``sys.executable`` is never started: the starts keep ``/proc/self/exe``."""
    (tmp_path / "ld.so").write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(tmp_path / "ld.so")
    if case == "copies":
        executable = tmp_path / "venv" / "bin" / "python"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"")
        (tmp_path / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        value = str(executable)
    else:
        value = ""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", value)
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    assert supervised_tree.supervisor_interpreter() == str(running)


@posix_only
@pytest.mark.parametrize("program", ["python3.12", "ldconfig", "ld", "lld.so"])
def test_a_program_that_is_not_a_loader_is_not_taken_for_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, program: str
) -> None:
    (tmp_path / program).write_bytes(b"")
    running = tmp_path / "exe"
    running.symlink_to(tmp_path / program)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(running))
    assert supervised_tree.supervisor_interpreter() == str(running)


@names_the_running_program
def test_a_start_whose_interpreter_path_is_gone_reads_as_a_removed_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The shim runs the program this process runs, which no removal takes away, so its
    own ``exec`` succeeds after an update removed the install this process was started
    from; the start still fails with ENOENT naming that path, so the chat says to restart
    (``acp.install_removed``) rather than start an agent whose install is gone."""
    gone = tmp_path / "0.14.1.1" / "bin" / "python3.12"
    monkeypatch.setattr(sys, "executable", str(gone))
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    monkeypatch.setattr(sandbox, "_INTERPRETER_ENOENT_DELAYS", ())
    with pytest.raises(FileNotFoundError) as sync_start:
        sandbox.run_limited(["/bin/true"], env=_ENV)

    async def one_shot() -> None:
        await kiro_prerequisite.spawn_supervised_oneshot(["/bin/true"], env=_ENV)

    with pytest.raises(FileNotFoundError) as async_start:
        asyncio.run(one_shot())
    for caught in (sync_start.value, async_start.value):
        assert caught.filename == str(gone)
        assert is_own_install_removed(caught)


@names_the_running_program
def test_a_start_rides_out_an_interpreter_path_mid_rebuild(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An install tree rebuilt in place is whole again a moment later: the start that
    lands while ``sys.executable`` is missing is retried, as where the shim runs it."""
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(sandbox, "_SHIM_ARGV_CACHE", {})
    monkeypatch.setattr(sandbox, "_INTERPRETER_ENOENT_DELAYS", (0.0,))
    retry = sandbox._retry_interpreter_enoent

    def rebuilt(exc: OSError, cmd: list[str], delay: float) -> bool:
        decided = retry(exc, cmd, delay)
        python.symlink_to(os.readlink("/proc/self/exe"))
        return decided

    monkeypatch.setattr(sandbox, "_retry_interpreter_enoent", rebuilt)
    done = sandbox.run_limited(
        ["/bin/sh", "-c", "echo rebuilt"],
        env=_ENV,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (done.returncode, done.stdout) == (0, b"rebuilt\n")


@posix_only
def test_where_the_shim_runs_the_path_its_own_exec_reports_it_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """macOS, and a Linux without ``/proc``: the shim runs ``sys.executable``, so the
    spawn wrapper adds nothing; the exec of the missing path fails as before."""
    gone = tmp_path / "gone" / "python3.12"
    monkeypatch.setattr(sys, "executable", str(gone))
    monkeypatch.setattr(supervised_tree, "_RUNNING_PROGRAM", str(tmp_path / "absent"))
    sandbox._fail_as_a_removed_interpreter([str(gone), "-I", "-S", "-c", "pass"])
