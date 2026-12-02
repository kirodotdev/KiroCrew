"""Windows teardown of a plugin that outlived its ``aws`` wrapper; nt is faked off Windows."""

from __future__ import annotations

import contextlib
import logging
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from kiro_crew import platform_compat
from kiro_crew.cloud import ssm
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_WRAPPER_PID = 4242
_WRAPPER_TOKEN = "133000000000000000"
_TASKKILL_BIN = r"C:\Windows\System32\taskkill.exe"


class _Forward:
    """A Popen stand-in carrying the record ``open_port_forward`` leaves on Windows."""

    def __init__(self, *, poll: int | None = 0, record: bool = True) -> None:
        self.pid = _WRAPPER_PID
        self._poll = poll
        self.terminated = False
        if record:
            self.ssm_pgid = None
            self.ssm_start_time: str | None = _WRAPPER_TOKEN
            self.ssm_local_port = 18443

    def poll(self) -> int | None:
        return self._poll

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        return 0


def _kill(proc: _Forward) -> None:
    ssm.kill_port_forward(cast(subprocess.Popen, proc))


class _Drain:
    """The pinned tree drain the reaper delegates to: records each call."""

    def __init__(self, result: bool | OSError) -> None:
        self.result = result
        self.calls: list[tuple[int, str, int]] = []

    def __call__(self, pid: int, token: str, sig: int) -> bool:
        self.calls.append((pid, token, sig))
        if isinstance(self.result, OSError):
            raise self.result
        return self.result


@pytest.fixture
def drain(monkeypatch):
    def _install(result: bool | OSError = True) -> _Drain:
        state = _Drain(result)
        monkeypatch.setattr(ssm.os, "name", "nt")
        monkeypatch.setattr(ssm.platform_compat, "kill_process_tree_pinned", state)
        monkeypatch.setattr(
            ssm.subprocess, "run", lambda argv, **_k: pytest.fail(f"spawned {argv!r}")
        )
        return state

    return _install


def _warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == ssm.logger.name and r.levelno == logging.WARNING
    ]


def test_an_exited_wrapper_is_drained_through_its_pinned_identity(drain, caplog) -> None:
    state = drain(True)

    with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
        _kill(_Forward())

    assert state.calls == [(_WRAPPER_PID, _WRAPPER_TOKEN, platform_compat.SIGKILL)]
    assert _warnings(caplog) == []


def test_a_forward_without_the_spawn_record_is_left_alone(drain, caplog) -> None:
    state = drain(True)

    with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
        _kill(_Forward(record=False))

    assert state.calls == []
    assert _warnings(caplog) == []


@pytest.mark.parametrize("result", [False, OSError("drain incomplete")])
def test_a_drain_that_does_not_complete_is_logged_with_the_port(drain, caplog, result) -> None:
    drain(result)

    with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
        _kill(_Forward())

    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "18443" in warnings[0]


def test_an_unreadable_wrapper_identity_is_reported(drain, caplog) -> None:
    state = drain(True)
    proc = _Forward()
    proc.ssm_start_time = None

    with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
        _kill(proc)

    assert state.calls == []
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "18443" in warnings[0]


def test_a_failed_tree_kill_reaps_what_the_parent_only_kill_left(drain, monkeypatch) -> None:
    state = drain(True)
    monkeypatch.setattr(ssm.platform_compat, "trusted_system_bin", lambda name: None)
    monkeypatch.setattr(
        ssm.os,
        "getpgid",
        lambda pid: (_ for _ in ()).throw(ProcessLookupError()),
        raising=False,
    )
    proc = _Forward(poll=None)

    _kill(proc)

    assert proc.terminated is True
    assert state.calls == [(_WRAPPER_PID, _WRAPPER_TOKEN, platform_compat.SIGKILL)]


def test_a_live_wrapper_gets_one_tree_kill_then_the_drain(drain, monkeypatch) -> None:
    """A wrapper can exit between poll() and taskkill, so the drain follows a tree kill too."""
    state = drain(True)
    calls: list[list[str]] = []

    class _R:
        returncode = 0

    def _run(argv, **_kwargs):
        calls.append(argv)
        return _R()

    monkeypatch.setattr(ssm.subprocess, "run", _run)
    monkeypatch.setattr(ssm.platform_compat, "trusted_system_bin", lambda name: _TASKKILL_BIN)

    _kill(_Forward(poll=None))

    assert calls == [[_TASKKILL_BIN, "/T", "/F", "/PID", str(_WRAPPER_PID)]]
    assert state.calls == [(_WRAPPER_PID, _WRAPPER_TOKEN, platform_compat.SIGKILL)]


def test_open_port_forward_records_what_the_teardown_reaps(drain, monkeypatch, caplog) -> None:
    state = drain(True)
    monkeypatch.setattr(ssm.platform_compat, "process_start_time", lambda pid: _WRAPPER_TOKEN)
    monkeypatch.setattr(ssm.platform_compat, "pgroup_of", lambda pid: None)
    monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
    # The faked os.name gives Path the Windows flavour, so no path may be resolved.
    monkeypatch.setattr(ssm, "build_port_forward_argv", lambda *_a: ["aws"])
    monkeypatch.setattr(ssm, "aws_spawn_env", lambda head: {})
    monkeypatch.setattr(ssm.subprocess, "Popen", lambda argv, **_k: _Forward(record=False))

    proc = ssm.open_port_forward("i-0abc", 5476, 18443, "dev", "us-east-1")
    assert (proc.ssm_start_time, proc.ssm_local_port) == (_WRAPPER_TOKEN, 18443)  # type: ignore[attr-defined]
    ssm.kill_port_forward(proc)

    assert state.calls == [(_WRAPPER_PID, _WRAPPER_TOKEN, platform_compat.SIGKILL)]
    monkeypatch.setattr(ssm.os, "name", "posix")
    assert ssm._spawned_start_time(proc) is None
    with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
        ssm.kill_port_forward(proc)
    assert len(state.calls) == 1 and _warnings(caplog) == []


#: Runs until its stop file appears, so cleanup ends it without signalling any pid.
_SLEEPING_PLUGIN = (
    "import os,sys,time\n"
    "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
    "end = time.monotonic() + 60\n"
    "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
)


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="Windows process tree")
def test_live_plugin_of_an_exited_wrapper_is_ended(tmp_path: Path, request, caplog) -> None:
    # The base interpreter, not the venv redirector's extra pid, so the plugin is
    # the wrapper's own child, as session-manager-plugin is aws.exe's.
    python = getattr(sys, "_base_executable", sys.executable)
    plugin = tmp_path / "plugin.py"
    plugin.write_text(_SLEEPING_PLUGIN, encoding="utf-8")
    pidfile = tmp_path / "plugin.pid"
    stop = tmp_path / "plugin.stop"
    wrapper = (
        "import os,subprocess,sys,time\n"
        f"subprocess.Popen([sys.executable, {str(plugin)!r}, {str(pidfile)!r}, {str(stop)!r}])\n"
        "end = time.monotonic() + 30\n"
        f"while not os.path.exists({str(pidfile)!r}) and time.monotonic() < end:\n"
        "    time.sleep(0.05)\n"
    )
    proc = subprocess.Popen([python, "-c", wrapper], cwd=tmp_path)

    def _cleanup() -> None:
        # The stop file ends the child; the wrapper exits once the child wrote its
        # pid, so the pidfile then names the child to wait for. No pid is signalled.
        stop.write_text("", encoding="utf-8")
        try:
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
        with contextlib.suppress(OSError, ValueError, AssertionError):
            child = int(pidfile.read_text(encoding="utf-8").strip())
            wait_until(lambda: not platform_compat.pid_exists(child))

    request.addfinalizer(_cleanup)
    proc.ssm_start_time = ssm._spawned_start_time(proc)  # type: ignore[attr-defined]
    proc.ssm_local_port = 0  # type: ignore[attr-defined]
    proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
    plugin_pid = int(
        wait_until(
            lambda: pidfile.read_text(encoding="utf-8").strip(),
            ignoring=(FileNotFoundError, PermissionError),
            describe=lambda: f"{pidfile} was never written",
        )
    )
    assert platform_compat.pid_exists(plugin_pid)

    with caplog.at_level(logging.WARNING, logger=ssm.logger.name):
        ssm.kill_port_forward(proc)

    assert _warnings(caplog) == []
    wait_until(
        lambda: not platform_compat.pid_exists(plugin_pid),
        timeout=10,  # flake-ok: the drain confirms exit; stay well under the stand-in's 60 s self-exit
        describe=lambda: "plugin that outlived its wrapper must be ended",
    )
