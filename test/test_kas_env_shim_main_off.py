"""Main's own tests for ``test_kas_env_shim.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path

import pytest

from kiro_crew import kas_env_shim
from kiro_crew.platform_compat_native import _JobObjectExtendedLimitInformation
from kiro_crew.program_resolution import home_collapsed


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


pytestmark = pytest.mark.usefixtures("keep_interpreter_signals")

SESSION, AGENT, SERVER, VERSION = "dashboard_chat-shim", "kirocrew", "srv", "a" * 32
REF = ["--session", SESSION, "--agent", AGENT, "--server", SERVER, "--version", VERSION]


@pytest.fixture
def home(tmp_path) -> Path:
    data_home = tmp_path / "crew-home"
    (data_home / kas_env_shim.SNAPSHOT_LEAF).mkdir(parents=True, mode=0o700)
    return data_home


def _path(home: Path) -> Path:
    return (
        home
        / kas_env_shim.SNAPSHOT_LEAF
        / kas_env_shim.snapshot_name(SESSION, AGENT, SERVER, VERSION)
    )


def _doc(**overrides) -> dict:
    doc = {
        kas_env_shim.SNAPSHOT_MARKER: kas_env_shim.SNAPSHOT_FORMAT,
        "session": SESSION,
        "agent": AGENT,
        "server": SERVER,
        "version": VERSION,
        "command": "server-bin",
        "args": ["--flag"],
        "env": {"TOKEN_FOR_TEST": "value"},
    }
    doc.update(overrides)
    return doc


def _write(home: Path, payload: bytes) -> Path:
    path = _path(home)
    path.write_bytes(payload)
    path.chmod(0o600)
    return path


def _environ(home: Path) -> dict[str, str]:
    return {"KIROCREW_HOME": str(home), "PATH": os.environ.get("PATH", "")}


def _refused(home: Path, capsys) -> str:
    with pytest.raises(SystemExit) as exc:
        kas_env_shim.resolve_launch(list(REF), _environ(home))
    assert exc.value.code == 78
    err = capsys.readouterr().err
    assert "value" not in err, "a refusal never prints an env value"
    return err


def _failing_open(monkeypatch, path: Path, error: type[OSError], times: int | None) -> list[str]:
    """Make the launcher's open of *path* raise *error* *times* times (``None``: always)."""
    real_open, tries = os.open, []
    code = errno.ENOENT if error is FileNotFoundError else errno.EACCES

    def _open(name, flags, *args, **kwargs):
        if os.fspath(name) == str(path):
            tries.append(name)
            if times is None or len(tries) <= times:
                raise error(code, os.strerror(code))
        return real_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(kas_env_shim.os, "open", _open)
    return tries


_LAUNCH = (["server-bin", "--flag"], {"TOKEN_FOR_TEST": "value"})


def _stub_resolve(monkeypatch) -> list[list[str]]:
    """Replace the snapshot read, so these tests reach only the exec tail.

    They force ``os.name`` to ``posix`` to pick the exec branch; the real read
    would then run POSIX-only ownership checks on a Windows host. The read
    itself is covered by the refusal tests above and by test_kas_env_launch.py.
    """
    refs: list[list[str]] = []

    def _resolve(argv, _environ):
        refs.append(list(argv))
        command, *args = _LAUNCH[0]
        return SERVER, {"command": command, "args": args, "env": dict(_LAUNCH[1])}, {}

    monkeypatch.setattr(kas_env_shim, "_resolve_snapshot", _resolve)
    return refs


class _Proc:
    def __init__(self, rc=None, error: BaseException | None = None):
        self.rc, self.error, self.terminated = rc, error, False

    def wait(self):
        if self.error is not None:
            raise self.error
        return self.rc

    def terminate(self):
        self.terminated = True


def _exit_raises(code):
    raise SystemExit(code)


@pytest.mark.parametrize(
    ("rc", "code"),
    [
        (0, 0),
        (3, 3),
        (-9, -9),
        (0xC0000005, -0x3FFFFFFB),  # access violation
        (0xC00000FD, -0x3FFFFF03),  # stack overflow
    ],
)
def test_the_windows_child_exits_with_the_servers_status(monkeypatch, tmp_path, rc, code):
    """A crash code reaches the engine as itself, not as the parent-gone 1.

    Windows reads the low 32 bits of the launcher's exit status back as its exit
    code, so the signed value ``os._exit`` accepts is the server's own code.
    """
    started: list[list[str]] = []

    def _popen(argv, **kwargs):
        assert (kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]) == (0, 1, 2)
        started.append(argv)
        return _Proc(rc)

    monkeypatch.setattr(kas_env_shim.shutil, "which", lambda name, path=None: name)
    monkeypatch.setattr(kas_env_shim.subprocess, "Popen", _popen)
    monkeypatch.setattr(kas_env_shim.os, "_exit", _exit_raises)
    with pytest.raises(SystemExit) as exc:
        kas_env_shim._spawn_child(["server-bin", "--flag"], {"PATH": str(tmp_path)})
    assert exc.value.code == code
    assert exc.value.code & 0xFFFFFFFF == rc & 0xFFFFFFFF
    assert started == [[str(tmp_path / "server-bin"), "--flag"]]


def test_the_windows_child_that_cannot_start_ends_with_the_one_line(monkeypatch, tmp_path, capsys):
    def _popen(*_a, **_k):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(kas_env_shim.os, "name", "nt")
    monkeypatch.setattr(kas_env_shim.shutil, "which", lambda name, path=None: name)
    monkeypatch.setattr(kas_env_shim.subprocess, "Popen", _popen)
    env = {"PATH": str(tmp_path), "TOKEN_FOR_TEST": "value"}
    with pytest.raises(SystemExit) as exc:
        kas_env_shim._spawn_child(["server-bin", "--flag"], env)
    assert exc.value.code == 127
    err = capsys.readouterr().err
    assert err == (
        f"kirocrew: MCP server resolved program: command=server-bin "
        f"path={home_collapsed(str(tmp_path / 'server-bin'))} via=path[0]\n"
        "kirocrew: MCP server command 'server-bin' could not be started: "
        "The system cannot find the file specified\n"
    )


def test_the_windows_child_is_stopped_when_the_launcher_is_interrupted(monkeypatch, tmp_path):
    proc = _Proc(error=KeyboardInterrupt())
    monkeypatch.setattr(kas_env_shim.shutil, "which", lambda name, path=None: name)
    monkeypatch.setattr(kas_env_shim.subprocess, "Popen", lambda argv, **_k: proc)
    with pytest.raises(KeyboardInterrupt):
        kas_env_shim._spawn_child(["server-bin"], {"PATH": str(tmp_path)})
    assert proc.terminated


class _Kernel32:
    """A fake kernel32 that records the job calls the launcher makes."""

    def __init__(self, *, assign_ok: bool = True, parent: int = 0):
        self.calls: list[tuple] = []
        self.flags: int | None = None
        k = self

        def create(attrs, name):
            k.calls.append(("create", attrs, name))
            return 0x1234

        def set_info(job, kind, info, size):
            k.flags = ctypes.cast(info, ctypes.POINTER(_JobObjectExtendedLimitInformation))[
                0
            ].BasicLimitInformation.LimitFlags
            k.calls.append(("set", job, kind))
            return 1

        def assign(job, process):
            k.calls.append(("assign", job, process))
            return 1 if assign_ok else 0

        self.CreateJobObjectW = create
        self.SetInformationJobObject = set_info
        self.GetCurrentProcess = lambda: -1
        self.AssignProcessToJobObject = assign
        self.CloseHandle = lambda handle: k.calls.append(("close", handle)) or 1
        self.OpenProcess = lambda access, inherit, pid: k.calls.append(("open", access, pid)) or (
            parent
        )
        self.WaitForSingleObject = lambda handle, ms: k.calls.append(("wait", handle, ms)) or 0


def _on_fake_windows(monkeypatch, kernel_factory) -> None:
    monkeypatch.setattr(kas_env_shim, "_on_windows", lambda: True)
    monkeypatch.setattr(kas_env_shim, "_kernel32", kernel_factory)
    monkeypatch.setattr(kas_env_shim, "_engine_pid", lambda: 4242)


_LAUNCHER = """
import subprocess, sys
from kiro_crew import kas_env_shim
assert kas_env_shim.windows_bind_children_to_self() is not None
import os
server = "import sys; sys.stdin.read()"
subprocess.Popen([sys.executable, "-c", server], stdin=0, stdout=1, stderr=2)
print("ready", os.getpid(), flush=True)
sys.stdin.read()
"""
#: The engine: starts the launcher on its own stdio, through the interpreter it is
#: given, and waits for it.
_ENGINE = """
import subprocess, sys
subprocess.run([sys.argv[2], "-c", sys.argv[1]], stdin=0, stdout=1, stderr=2)
"""
