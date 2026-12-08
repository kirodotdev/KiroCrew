"""An SSM teardown reaches a ``session-manager-plugin`` that outlived its wrapper.

The SSM child is the ``aws`` wrapper; the plugin it starts holds the forwarded port
and inherits the child's stdout/stderr pipes. When the plugin survives the wrapper
(it does not finish on SIGTERM while closing a session to a target that is gone),
``proc.wait()`` cannot return -- asyncio waits for every pipe to close -- so the
tunnel's monitor never reports the exit and self-heal never starts. These tests
spawn a real POSIX tree of that shape: a wrapper that leads its own group and a
grandchild that ignores SIGTERM and holds the pipes.

The probe-forced teardown's own reporting (a raised teardown, a forward still up
afterwards) is covered with a stubbed ``_terminate``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.instances import ssh_tunnel_manager as stm
from kiro_crew.instances import ssh_tunnel_manager_child as child_mod
from kiro_crew.instances.ssh_tunnel_manager import TunnelState, _SshTunnel
from kiro_crew.testing.wait import async_wait_until, await_until

#: Bound on how long a stand-in process may outlive a test that failed to reap it.
#: Kept well above the ``await_until`` ceiling: a stand-in that ended on its own
#: before the test gave up would close its pipes and let a broken teardown pass.
_STRAY_CAP_SECS = 300

# The stand-in plugin ignores SIGTERM, so it must not depend on a test's cleanup to
# end: it also exits once the process that imported this module (the pytest
# worker) is gone, and after _STRAY_CAP_SECS regardless. That bounds a stray tree
# on every path, including a cancellation that lands before a test owns the tree.
_GRANDCHILD = (
    "import os, signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print(os.getpid(), flush=True)\n"
    f"owner, deadline = {os.getpid()}, time.monotonic() + {_STRAY_CAP_SECS}\n"
    "while time.monotonic() < deadline:\n"
    "    try:\n"
    "        os.kill(owner, 0)\n"
    "    except ProcessLookupError:\n"
    "        break\n"
    "    time.sleep(0.2)\n"
)

_WRAPPER = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdin=subprocess.DEVNULL)\n"
    "if sys.argv[2] == 'exit':\n"
    "    sys.stdin.readline()\n"
    "    sys.exit(0)\n"
    f"time.sleep({_STRAY_CAP_SECS})\n"
)


def _ssm_tunnel(**kwargs: Any) -> _SshTunnel:
    return _SshTunnel(
        "cd-1", "", 53997, 7777, transport="ssm", ssm_target="i-0123456789abcdef0", **kwargs
    )


async def _spawn_tree(cwd: Path, mode: str) -> asyncio.subprocess.Process:
    """Spawn the wrapper the way ``_SshTunnel.start`` spawns an SSM child."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _WRAPPER,
        _GRANDCHILD,
        mode,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        cwd=str(cwd),
    )
    assert proc.stdout is not None
    try:
        await asyncio.wait_for(proc.stdout.readline(), timeout=30)  # the plugin is up
    except BaseException:
        # The callers' cleanup has not started yet: reap the tree here, then re-raise.
        _kill_group(proc.pid)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=30)
        raise
    return proc


def _kill_group(pgid: int) -> None:
    with contextlib.suppress(Exception):
        platform_compat.kill_process_group(pgid, platform_compat.SIGKILL)


@pytest.fixture
def fast_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(child_mod, "_TERMINATE_WAIT_SECS", 1.0)
    monkeypatch.setattr(child_mod, "_EXITED_SETTLE_SECS", 0.5)


async def _connected_tunnel(proc: asyncio.subprocess.Process, exits: list[str]) -> _SshTunnel:
    """A CONNECTED tunnel supervising *proc*, its monitor already waiting."""
    tunnel = _ssm_tunnel(on_exit=exits.append)
    tunnel._proc = proc
    tunnel._child_pgid = _SshTunnel._spawned_group(proc)
    assert tunnel._child_pgid == proc.pid
    tunnel.status.state = TunnelState.CONNECTED
    tunnel._probe_failed = True
    tunnel._monitor_task = asyncio.create_task(tunnel._monitor())
    await asyncio.sleep(0)  # the monitor enters wait() while the wrapper runs
    return tunnel


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX process groups")
class TestSurvivingPluginIsReaped:
    @pytest.mark.asyncio
    async def test_a_plugin_that_ignores_sigterm_is_killed_after_the_wrapper_dies(
        self, tmp_path: Path, fast_waits: None
    ) -> None:
        proc = await _spawn_tree(tmp_path, "wait")
        exits: list[str] = []
        try:
            tunnel = await _connected_tunnel(proc, exits)
            monitor = tunnel._monitor_task
            assert monitor is not None
            await tunnel._terminate()
            await await_until(monitor, what="the monitor reports the exit")
            assert exits == ["cd-1"]
            assert tunnel.status.state == TunnelState.ERROR
        finally:
            _kill_group(proc.pid)

    @pytest.mark.asyncio
    async def test_a_plugin_left_behind_by_an_exited_wrapper_is_killed(
        self, tmp_path: Path, fast_waits: None
    ) -> None:
        proc = await _spawn_tree(tmp_path, "exit")
        exits: list[str] = []
        try:
            tunnel = await _connected_tunnel(proc, exits)
            monitor = tunnel._monitor_task
            assert monitor is not None
            assert proc.stdin is not None
            proc.stdin.write(b"go\n")  # the wrapper exits; the plugin stays
            await async_wait_until(lambda: proc.returncode is not None)
            assert not monitor.done()  # the plugin holds the pipes
            await tunnel._terminate()
            await await_until(monitor, what="the monitor reports the exit")
            assert exits == ["cd-1"]
        finally:
            _kill_group(proc.pid)

    @pytest.mark.asyncio
    async def test_a_probe_forced_teardown_ends_in_on_exit(
        self, tmp_path: Path, fast_waits: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The reported failure end to end: started tunnel, failed probe, recovery."""
        monkeypatch.setattr(stm, "_PROBE_INTERVAL", 0.05)
        tunnel = _ssm_tunnel(on_exit=None, probe_failure_threshold=1)
        exited: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        def _on_exit(instance_id: str) -> None:
            if not exited.done():
                exited.set_result(instance_id)

        tunnel._on_exit = _on_exit
        argv = [sys.executable, "-c", _WRAPPER, _GRANDCHILD, "wait"]
        monkeypatch.setattr(tunnel, "_build_argv", lambda: argv)

        async def _plugin_listening() -> bool:
            # Stands in for the plugin's bound port: up only once it printed its pid.
            return bool(tunnel._stdout_buf.strip())

        async def _zombie() -> bool:
            return False  # the forward relays nothing

        monkeypatch.setattr(tunnel, "_port_reachable", _plugin_listening)
        monkeypatch.setattr(tunnel, "_forward_alive", _zombie)
        monkeypatch.chdir(tmp_path)
        pgid: int | None = None
        try:
            assert await tunnel.start()
            spawned = tunnel._proc
            assert spawned is not None
            pgid = spawned.pid
            assert tunnel._child_pgid == pgid
            assert await await_until(exited, what="on_exit fires") == "cd-1"
            assert "health probe failed" in tunnel.status.error
        finally:
            if pgid is not None:
                _kill_group(pgid)
            await tunnel.stop()

    @pytest.mark.asyncio
    async def test_a_child_whose_pipes_have_closed_signals_no_group(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An exited child with no pipe left open needs no group signal."""
        signalled: list[int] = []
        monkeypatch.setattr(
            platform_compat, "kill_process_group", lambda pgid, sig: signalled.append(pgid)
        )

        class _Exited:
            returncode = 0
            pid = 4242

            async def wait(self) -> int:
                return 0

        tunnel = _ssm_tunnel()
        tunnel._proc = _Exited()  # type: ignore[assignment]
        tunnel._child_pgid = 4242
        await tunnel._terminate()
        assert signalled == []
        assert tunnel._proc is None


class TestProbeTeardownReporting:
    @pytest.mark.asyncio
    async def test_the_probe_loop_reports_a_teardown_that_did_not_take_effect(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(stm, "_PROBE_INTERVAL", 0.01)
        monkeypatch.setattr(child_mod, "_PROBE_TEARDOWN_CONFIRM_SECS", 0.05)
        tunnel = _ssm_tunnel(probe_failure_threshold=1)
        tunnel.status.state = TunnelState.CONNECTED

        async def _zombie() -> bool:
            return False

        async def _no_effect() -> None:
            return None

        tunnel._forward_alive = _zombie  # type: ignore[method-assign]
        tunnel._terminate = _no_effect  # type: ignore[method-assign]
        monitor = asyncio.create_task(asyncio.Event().wait())  # never reports an exit
        tunnel._monitor_task = monitor
        try:
            with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
                await tunnel._probe_loop()
                await async_wait_until(
                    lambda: any("is still up" in r.getMessage() for r in caplog.records),
                    timeout=10,
                )
        finally:
            monitor.cancel()

    @pytest.mark.asyncio
    async def test_a_forward_still_up_after_teardown_is_logged(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(child_mod, "_PROBE_TEARDOWN_CONFIRM_SECS", 0.05)
        tunnel = _ssm_tunnel()
        tunnel.status.state = TunnelState.CONNECTED

        async def _noop() -> None:
            return None

        tunnel._terminate = _noop  # type: ignore[method-assign]
        monitor = asyncio.create_task(asyncio.Event().wait())  # never reports an exit
        tunnel._monitor_task = monitor
        try:
            with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
                await tunnel._probe_teardown()
        finally:
            monitor.cancel()
        assert any("is still up" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_a_teardown_that_raises_is_logged_with_its_cause(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        tunnel = _ssm_tunnel()

        async def _boom() -> None:
            raise PermissionError("not permitted")

        tunnel._terminate = _boom  # type: ignore[method-assign]
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        tunnel._monitor_task = asyncio.ensure_future(done)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
            await tunnel._probe_teardown()
        messages = [r.getMessage() for r in caplog.records]
        assert any("PermissionError: not permitted" in m for m in messages)
        assert not any("is still up" in m for m in messages)

    @pytest.mark.asyncio
    async def test_a_monitor_that_reports_the_exit_logs_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        tunnel = _ssm_tunnel()

        async def _noop() -> None:
            return None

        tunnel._terminate = _noop  # type: ignore[method-assign]
        tunnel._monitor_task = asyncio.ensure_future(asyncio.sleep(0))
        with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
            await tunnel._probe_teardown()
        assert [
            r for r in caplog.records if r.name == "kiro_crew.instances.ssh_tunnel_manager"
        ] == []


@pytest.mark.asyncio
async def test_a_tunnel_that_never_spawned_has_no_group_to_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signalled: list[int] = []
    monkeypatch.setattr(
        platform_compat, "kill_process_group", lambda pgid, sig: signalled.append(pgid)
    )

    class _Exited:
        returncode = 0
        pid = 4242

    tunnel = _ssm_tunnel()
    tunnel._proc = _Exited()  # type: ignore[assignment]
    await tunnel._terminate()
    assert signalled == []
    assert tunnel._proc is None


def test_spawned_group_refuses_a_child_that_does_not_lead_its_group() -> None:
    class _Proc:
        returncode = None
        pid: Any = os.getpid()

    if platform_compat.IS_POSIX and os.getpgid(0) == os.getpid():
        pytest.skip("this test process happens to lead its own group")
    assert _SshTunnel._spawned_group(_Proc()) is None  # type: ignore[arg-type]


class _Pipe:
    def __init__(self, eof: bool) -> None:
        self._eof = eof

    def at_eof(self) -> bool:
        return self._eof


class _ExitedWrapper:
    """An ``aws`` wrapper that has exited; *eof* says whether its pipes closed."""

    returncode = 0
    pid = 4242

    def __init__(self, eof: bool) -> None:
        self.stdout = _Pipe(eof)
        self.stderr = _Pipe(eof)

    async def wait(self) -> int:
        return 0


class TestWindowsSurvivorWarning:
    """Windows records no group, so a plugin holding the pipes is only logged."""

    @pytest.fixture
    def signals(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        sent: list[str] = []
        # Zero: a pipe still open fails the very first settle check, deterministically.
        monkeypatch.setattr(child_mod, "_EXITED_SETTLE_SECS", 0)
        monkeypatch.setattr(
            platform_compat, "kill_process_group", lambda pgid, sig: sent.append("group")
        )

        async def _tree(pid: int, sig: Any = None) -> bool:
            sent.append("tree")
            return True

        monkeypatch.setattr(platform_compat, "kill_process_tree_async", _tree)
        return sent

    @staticmethod
    async def _stop(eof: bool, caplog: pytest.LogCaptureFixture) -> list[str]:
        tunnel = _ssm_tunnel()
        tunnel._proc = _ExitedWrapper(eof)  # type: ignore[assignment]
        tunnel._child_pgid = None
        tunnel.status.state = TunnelState.CONNECTED
        with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
            await tunnel.stop()
        assert tunnel.status.state == TunnelState.STOPPED
        return [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.instances.ssh_tunnel_manager" and r.levelno == logging.WARNING
        ]

    @pytest.mark.asyncio
    async def test_open_pipes_after_stop_log_the_held_port(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        signals: list[str],
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        warnings = await self._stop(False, caplog)
        assert len(warnings) == 1
        assert "cd-1" in warnings[0]
        assert "127.0.0.1:53997 may still be held" in warnings[0]
        assert signals == []

    @pytest.mark.asyncio
    async def test_closed_pipes_after_stop_log_nothing(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        signals: list[str],
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        assert await self._stop(True, caplog) == []
        assert signals == []

    @pytest.mark.asyncio
    async def test_posix_without_a_group_still_counts_as_settled(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        signals: list[str],
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(platform_compat, "IS_POSIX", True)
        assert await self._stop(False, caplog) == []
        assert signals == []


class TestWindowsPinnedDrain:
    """With the wrapper's creation time recorded, Windows ends the plugin it left."""

    @pytest.fixture(autouse=True)
    def windows(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        _floor_monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        _floor_monkeypatch.setattr(child_mod, "_EXITED_SETTLE_SECS", 0)
        _floor_monkeypatch.setattr(child_mod, "_TERMINATE_WAIT_SECS", 0)

    @staticmethod
    async def _stop(
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        *,
        token: str | None,
        drain: Any,
    ) -> tuple[list[str], list[tuple[int, str, int]]]:
        calls: list[tuple[int, str, int]] = []
        wrapper = _ExitedWrapper(False)

        def _pinned(pid: int, start: str, sig: int) -> bool:
            calls.append((pid, start, sig))
            return drain(wrapper)

        monkeypatch.setattr(platform_compat, "kill_process_tree_pinned", _pinned)
        tunnel = _ssm_tunnel()
        tunnel._proc = wrapper  # type: ignore[assignment]
        tunnel._child_pgid = None
        tunnel._child_start_time = token
        tunnel.status.state = TunnelState.CONNECTED
        with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
            await tunnel.stop()
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.instances.ssh_tunnel_manager" and r.levelno == logging.WARNING
        ]
        return warnings, calls

    @pytest.mark.asyncio
    async def test_a_drained_plugin_frees_the_port_without_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        def _drain(wrapper: _ExitedWrapper) -> bool:
            wrapper.stdout._eof = wrapper.stderr._eof = True  # the plugin's pipes close
            return True

        warnings, calls = await self._stop(monkeypatch, caplog, token="1337", drain=_drain)
        assert warnings == []
        assert calls == [(4242, "1337", platform_compat.SIGKILL)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", ["refused", "raised", "unsettled"])
    async def test_a_drain_that_does_not_free_the_port_logs_it_once(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, outcome: str
    ) -> None:
        def _drain(wrapper: _ExitedWrapper) -> bool:
            if outcome == "raised":
                raise OSError("incomplete cleanup")
            return outcome == "unsettled"

        warnings, calls = await self._stop(monkeypatch, caplog, token="1337", drain=_drain)
        assert len(warnings) == 1
        assert "127.0.0.1:53997 may still be held" in warnings[0]
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_no_recorded_identity_signals_nothing(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        warnings, calls = await self._stop(monkeypatch, caplog, token=None, drain=lambda w: True)
        assert len(warnings) == 1
        assert calls == []

    def test_the_identity_is_read_for_a_windows_ssm_wrapper_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "process_start_time", lambda pid: f"t{pid}")
        wrapper = _ExitedWrapper(False)
        assert _SshTunnel._spawned_start_time(wrapper, "ssm") == "t4242"  # type: ignore[arg-type]
        assert _SshTunnel._spawned_start_time(wrapper, "ssh") is None  # type: ignore[arg-type]
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert _SshTunnel._spawned_start_time(wrapper, "ssm") is None  # type: ignore[arg-type]


#: Prints its pid on the pipes it inherited, then holds them until its stop file
#: appears, so cleanup ends it without signalling any pid; 60 s bounds a stray one.
_PIPE_HOLDING_PLUGIN = (
    "import os, sys, time\n"
    "print(os.getpid(), flush=True)\n"
    "end = time.monotonic() + 60\n"
    "while not os.path.exists(sys.argv[1]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
)

#: Starts the plugin on its own pipes, then exits once its go file appears.
_EXITING_WRAPPER = (
    "import os, subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
    "end = time.monotonic() + 60\n"
    "while not os.path.exists(sys.argv[3]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
)


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="Windows process tree")
@pytest.mark.asyncio
async def test_windows_stop_ends_the_plugin_an_exited_wrapper_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A started Windows tunnel whose wrapper exited: stop ends the plugin, no warning."""
    # The base interpreter, not the venv redirector's extra pid, so the plugin is the
    # wrapper's own child, as session-manager-plugin is aws.exe's.
    python = getattr(sys, "_base_executable", sys.executable)
    stop, go = tmp_path / "plugin.stop", tmp_path / "wrapper.go"
    argv = [python, "-c", _EXITING_WRAPPER, _PIPE_HOLDING_PLUGIN, str(stop), str(go)]
    tunnel = _ssm_tunnel()
    monkeypatch.setattr(tunnel, "_spawn_argv_env", lambda: (argv, dict(os.environ)))

    async def _plugin_listening() -> bool:
        # Stands in for the plugin's bound port: up once it printed its pid.
        return bool(tunnel._stdout_buf.strip())

    monkeypatch.setattr(tunnel, "_port_reachable", _plugin_listening)
    plugin = 0
    try:
        assert await tunnel.start()
        proc = tunnel._proc
        assert proc is not None
        plugin = int(tunnel._stdout_buf.split()[0])
        go.write_text("", encoding="utf-8")  # the wrapper exits; the plugin keeps the pipes
        await async_wait_until(lambda: proc.returncode is not None)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.instances.ssh_tunnel_manager"):
            await tunnel.stop()
        assert [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.instances.ssh_tunnel_manager" and r.levelno >= logging.WARNING
        ] == []
        await async_wait_until(
            lambda: not platform_compat.pid_exists(plugin),
            timeout=10,  # flake-ok: the drain confirms exit, well under the 60 s self-exit
        )
    finally:
        stop.write_text("", encoding="utf-8")
        go.write_text("", encoding="utf-8")
        await tunnel.stop()
        if plugin:
            await async_wait_until(lambda: not platform_compat.pid_exists(plugin))
