"""Another process cannot write on the channel a server hands its secret over.

The test process plays the host: it opens the channel, starts a server on it and reads
what arrives. Before the server makes its secret, another process of the same user tries
the channel: from outside any sandbox, from inside the real one (Linux namespaces, macOS
Seatbelt), and on Windows from Low integrity, where the masked harnesses run.

What the proof does not cover is in ``docs/system-specs/modules/channel-host.md`` ("What
the proof covers on each system"). The last test only records a fact about macOS.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import sandbox
from kiro_crew.channel_host import proof_channel
from kiro_crew.config import paths
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, default_timeout

pytestmark = [
    pytest.mark.xdist_group(name="channel_proof_real_sandbox"),
    pytest.mark.timeout(400),
]

#: The server: up, then its secret once it is told to go.
_SERVER = """
import hashlib, os, sys, time
from kirocrew_channel_kit.owner import exit_with_parent, host_secret
exit_with_parent()
up, go, made = sys.argv[1:]
open(up, "w").close()
while not os.path.exists(go):
    time.sleep(0.02)
secret = host_secret()
with open(made, "w", encoding="utf-8") as fh:
    fh.write(hashlib.sha256(secret).hexdigest())
time.sleep(600)
"""

#: The other process: every way in by a name or a number it could learn.
_OTHER = r"""
import json, os, sys
host, server, name = (int(a) for a in sys.argv[1:4])
junk = b"x" * 32
report = {}
def attempt(label, step):
    try:
        step()
        report[label] = "reached"
    except OSError as exc:
        report[label] = f"refused {exc.errno}"
def by_path(path):
    fd = os.open(path, os.O_WRONLY)
    try:
        os.write(fd, junk)
    finally:
        os.close(fd)
if sys.platform == "win32":
    # No try by number: a handle's number means something else in each process.
    found = [p for p in os.listdir("\\\\.\\pipe\\") if p.startswith(f"python-pipe-{host}-")]
    for n, pipe in enumerate(found):
        attempt(f"pipe {n}", lambda: by_path("\\\\.\\pipe\\" + pipe))
    report["pipes"] = len(found)
else:
    attempt("number", lambda: os.write(name, junk))
    attempt("dev", lambda: by_path(f"/dev/fd/{name}"))
    attempt("proc", lambda: by_path(f"/proc/{server}/fd/{name}"))
report["marker"] = os.environ.get("KIROCREW_SANDBOX_ACTIVE")
print("REPORT " + json.dumps(report), flush=True)
"""

#: An idle process that names itself: on Windows a virtual environment's launcher
#: stands between it and whoever started it.
_IDLE = """
import os, sys, time
from kirocrew_channel_kit.owner import exit_with_parent
exit_with_parent()
print(os.getpid(), flush=True)
time.sleep(600)
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.fixture
def idle(home: Path) -> Iterator[int]:
    """The pid of an idle Python process of this user."""
    with subprocess.Popen(
        [sys.executable, "-c", _IDLE], cwd=home, stdout=subprocess.PIPE, encoding="utf-8"
    ) as proc:
        try:
            assert proc.stdout is not None
            yield int(proc.stdout.readline())
        finally:
            proc.kill()


def _require_sandbox() -> None:
    if sys.platform == "win32":
        pytest.skip("Windows has no Kiro Crew sandbox: Low integrity is its own case")
    if sys.platform == "linux":
        if not sandbox.userns_available():
            pytest.skip("this host cannot build the namespace sandbox")
        return
    probe = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        check=False,
        timeout=default_timeout(),
    )
    if probe.returncode != 0:
        pytest.skip("already inside a sandbox: sandbox_apply is refused")


def _run(argv: list[str], cwd: Path) -> str:
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    done = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=default_timeout(),
    )
    return done.stdout + done.stderr


def _run_sandboxed(argv: list[str], cwd: Path) -> str:
    wrapped, cleanup = sandbox.wrap_argv(argv, "standard")
    try:
        return _run(wrapped, cwd)
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)


#: Runs its arguments at Low integrity, on the token the Windows harness mask builds.
_LOW = r"""
import ctypes, os, sys
from ctypes import wintypes as W
from kiro_crew import sandbox_windows_launcher as mask
advapi32, kernel32 = mask._win()
token, user = mask.build_token(advapi32, kernel32)
process, job = mask.start_harness(advapi32, kernel32, token, user, sys.argv[1:], dict(os.environ))
kernel32.WaitForSingleObject(process, 60000)
code = W.DWORD()
kernel32.GetExitCodeProcess(process, ctypes.byref(code))
kernel32.TerminateJobObject(job, 1)
sys.exit(code.value)
"""


def _run_low(argv: list[str], cwd: Path) -> str:
    return _run([sys.executable, "-c", _LOW, *argv], cwd)


def _report(output: str) -> dict[str, Any]:
    lines = [ln for ln in output.splitlines() if ln.startswith("REPORT ")]
    assert len(lines) == 1, output
    report = json.loads(lines[0][len("REPORT ") :])
    assert isinstance(report, dict)
    return report


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["outside", "sandbox", "low"])
async def test_no_other_process_writes_on_the_channel(where: str, home: Path) -> None:
    run: Callable[[list[str], Path], str] = _run
    if where == "sandbox":
        await asyncio.to_thread(_require_sandbox)
        run = _run_sandboxed
    elif where == "low":
        if sys.platform != "win32":
            pytest.skip("integrity levels are Windows' own")
        run = _run_low
    up, go, made = home / "up", home / "go", home / "made"
    channel = proof_channel.open_channel()
    assert channel is not None
    try:
        server = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _SERVER,
            *(str(p) for p in (up, go, made)),
            env={**os.environ, "CHANNEL_PROOF_FD": channel.name},
            cwd=home,
            **channel.spawn_args,
        )
        channel.close_theirs()
        try:
            await async_wait_until(up.exists)
            other = [sys.executable, "-c", _OTHER, str(os.getpid()), str(server.pid), channel.name]
            report = _report(await asyncio.to_thread(run, other, home))
            if where == "sandbox":
                assert report["marker"] == "1", report
            if sys.platform == "win32" and where == "outside":
                assert report["pipes"] >= 1, report  # it did find the channel's own name
            assert "reached" not in report.values(), report
            go.touch()
            # The server's own secret came, whole: nothing was put in front of it.
            got = await asyncio.wait_for(channel.read_secret(), FALLBACK_TIMEOUT_SECS)
            # Not published by a rename: some agent sandboxes refuse one to a server
            # that closed its memory, so its length says the file is whole.
            await async_wait_until(lambda: made.exists() and len(made.read_bytes()) == 64)
            assert hashlib.sha256(got).hexdigest() == made.read_text(encoding="utf-8")
        finally:
            with contextlib.suppress(ProcessLookupError):
                server.kill()
            await server.wait()
    finally:
        channel.close_theirs()
        channel.close()


#: Asks Windows for the rights over a process that its memory and handles need.
_RIGHTS = r"""
import ctypes, json, sys
from ctypes import wintypes as W
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = W.HANDLE
kernel32.OpenProcess.argtypes = (W.DWORD, W.BOOL, W.DWORD)
rights = {"handles": 0x0040, "read": 0x0010, "write": 0x0028, "thread": 0x0002}
given = {n: bool(kernel32.OpenProcess(r, False, int(sys.argv[1]))) for n, r in rights.items()}
print("REPORT " + json.dumps(given), flush=True)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="integrity levels are Windows' own")
def test_a_low_integrity_harness_gets_no_right_over_another_process(home: Path, idle: int) -> None:
    """The masked harnesses run at that level. The control, at the user's own level, is
    given the rights: the limit the spec states for an ordinary Windows chat."""
    ask = [sys.executable, "-c", _RIGHTS, str(idle)]
    assert set(_report(_run(ask, home)).values()) == {True}
    assert set(_report(_run_low(ask, home)).values()) == {False}


@pytest.mark.skipif(sys.platform != "darwin", reason="a fact about macOS")
def test_record_whether_a_debugger_attaches_from_the_macos_sandbox(
    home: Path, idle: int, record_property: Callable[[str, object], None]
) -> None:
    """Records only: no answer fails it. It attaches to an idle Python of its own, never
    to a channel server. The answers say whether a Seatbelt rule is worth asking for, and
    whether this macOS accepts the rule's form."""
    _require_sandbox()
    debugger = "/usr/bin/lldb"
    attach = [debugger, "--batch", "-p", str(idle), "-o", "detach"]
    rule = "(deny mach-priv-task-port (require-not (target same-sandbox)))"
    ruled = ["/usr/bin/sandbox-exec", "-p", f"(version 1)(allow default){rule}", *attach]
    runs: dict[str, Callable[[], str]] = {
        "no sandbox": lambda: _run(attach, home),
        "chat sandbox": lambda: _run_sandboxed(attach, home),
        "with the rule": lambda: _run(ruled, home),
    }
    for label, run in runs.items():
        try:
            output = run() if os.path.exists(debugger) else "no debugger on this machine"
        except (OSError, subprocess.SubprocessError) as exc:
            output = type(exc).__name__
        attached = f"Process {idle} stopped" in output
        answer = "attached" if attached else "did not attach: " + output.strip()[-300:]
        record_property(f"debugger, {label}", answer)
        warnings.warn(f"recorded: debugger, {label}: {answer}", stacklevel=1)
