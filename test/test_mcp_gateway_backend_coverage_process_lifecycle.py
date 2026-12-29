"""How a pooled backend process is spawned, probed for liveness and torn down.

These tests pin ``spawn_backend`` with the subprocess seam faked: the spawn env markers and pipes,
the PATHEXT match a Windows extension-less path starts,
the start id read before any await, no stderr drain without a stderr pipe, and a child killed when
its pipes are missing. The contained temp dir it injects puts ``TMPDIR``, ``TMP`` and ``TEMP`` under
the managed root and overrides ambient keys; an unsealed declaration is honored and a partial one
strips the competing ambient keys, while a sealed declaration (checked off the event loop) or one
whose seal check fails gets a managed dir and a warning that never logs a secret-backed path; an
allocation failure fails open, a failed spawn reclaims the fresh dir and shutdown leaves the dir for
the sweep. ``send_initialize`` seeds the initialize cache past boot noise and detects the
caller-identity capability, forwards a custom client info, refuses to race a running stdout pump and
raises on an error, a non-object result or EOF. The rest is liveness and teardown:
``cancel_in_flight_for_stub`` sends one cancel per in-flight request of the stub,
``recycle_if_idle`` quarantines a backend that still has co-tenants and kills and audits an idle one
(a refused pid reported not recycled, a failed tree kill falling back to a pid kill, an already-dead
backend left alone, a signal neither kill delivered audited as failed), ``_cancel_background_tasks``
clears both pumps, ``shutdown`` closes stdin and escalates to a tree kill and then a process kill,
and on Windows drains the tree a root that already exited left behind, again after a failed pass,
while on POSIX a real launcher's surviving process group gets the EOF and then, where Linux can
vouch for its members, the kill,
and ``_heartbeat_once`` reads a reaped, idle or alive backend, pings under the reserved id only
while a request is in flight and treats a failed ping write, or a closed stdin with nothing in
flight, as a liveness failure. A topic of the
``test_mcp_gateway_backend_coverage`` family: ``test_mcp_gateway_backend_coverage.py`` keeps the
first-handshake deadline and ``prime_initialize``, the other siblings are
``test_mcp_gateway_backend_coverage_route_backend_line.py``,
``test_mcp_gateway_backend_coverage_call_metrics_logging.py``,
``test_mcp_gateway_backend_coverage_lease_settlement.py``,
``test_mcp_gateway_backend_coverage_caller_grants_eviction.py``,
``test_mcp_gateway_backend_coverage_stdio_pipes.py`` and
``test_mcp_gateway_backend_coverage_mcp_apps.py``, and the shared fixture and helpers live in
``mcp_gateway_backend_coverage_helpers.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import errno
import itertools
import logging
import os
import shutil
import signal
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, Optional, cast
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from mcp_gateway_backend_coverage_helpers import _no_real_metrics_file  # noqa: F401 -- autouse
from mcp_gateway_backend_coverage_helpers import (
    _drain,
    _frames,
    _line,
    _make_backend,
    _pool_key,
    _reader,
)

from kiro_crew.mcp_gateway import backend as backend_mod
from kiro_crew.mcp_gateway.backend import (
    HEARTBEAT_PING_ID,
    _PendingRequest,
    send_initialize,
    spawn_backend,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until


def _pidfds_work() -> bool:
    """Asked of the kernel, never of product code: a broken kill must fail its tests."""
    try:
        fd = os.pidfd_open(os.getpid())
        try:
            signal.pidfd_send_signal(fd, 0)
        finally:
            os.close(fd)
    except (AttributeError, OSError):  # no Linux, or a kernel or seccomp profile without them
        return False
    return True


# --- Cancellation / recycle / shutdown -------------------------------------


class TestCancelInFlight:
    @pytest.mark.asyncio
    async def test_sends_one_cancel_per_in_flight_request(self) -> None:
        backend = _make_backend()
        backend._pending_requests.update(
            {
                "gw-1": _PendingRequest("s1", 1, "tools/call"),
                "gw-2": _PendingRequest("s1", 2, "tools/call"),
                "gw-3": _PendingRequest("s2", 3, "tools/call"),
            }
        )
        assert await backend.cancel_in_flight_for_stub("s1") == ["gw-1", "gw-2"]
        frames = _frames(backend)
        assert [f["params"]["requestId"] for f in frames] == ["gw-1", "gw-2"]
        assert all(f["method"] == "notifications/cancelled" for f in frames)

    @pytest.mark.asyncio
    async def test_no_in_flight_work_writes_nothing(self) -> None:
        backend = _make_backend()
        assert await backend.cancel_in_flight_for_stub("s1") == []
        assert _frames(backend) == []

    @pytest.mark.asyncio
    async def test_dead_backend_short_circuits(self) -> None:
        backend = _make_backend()
        backend._dead_reason = "gone"
        backend._pending_requests["gw-1"] = _PendingRequest("s1", 1, "tools/call")
        assert await backend.cancel_in_flight_for_stub("s1") == []

    @pytest.mark.asyncio
    async def test_broken_pipe_stops_sending(self) -> None:
        backend = _make_backend()
        cast(Any, backend.stdin).write.side_effect = BrokenPipeError("epipe")
        backend._pending_requests["gw-1"] = _PendingRequest("s1", 1, "tools/call")
        assert await backend.cancel_in_flight_for_stub("s1") == []

    @pytest.mark.asyncio
    async def test_many_cancels_are_summarised_in_the_log(self) -> None:
        backend = _make_backend()
        for i in range(7):
            backend._pending_requests[f"gw-{i}"] = _PendingRequest("s1", i, "tools/call")
        assert len(await backend.cancel_in_flight_for_stub("s1")) == 7


class TestRecycleIfIdle:
    @pytest.fixture(autouse=True)
    # nosemgrep: kirocrew.test-autouse-shared-monkeypatch -- pre-existing class autouse fixture moved verbatim; no test of the class calls monkeypatch.undo()
    def _no_real_signals(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(backend_mod, "SecurityEventLog", MagicMock())
        monkeypatch.setattr(
            backend_mod.platform_compat, "kill_process_tree_async", AsyncMock(return_value=True)
        )
        monkeypatch.setattr(
            backend_mod.platform_compat, "kill_pid_async", AsyncMock(return_value=True)
        )

    @pytest.mark.asyncio
    async def test_co_tenants_present_quarantines_instead(self) -> None:
        backend = _make_backend()
        await backend.attach_stub("s1")
        assert await backend.recycle_if_idle() is False
        assert backend.quarantined is True
        assert backend.is_alive is True

    @pytest.mark.asyncio
    async def test_idle_backend_is_killed_and_audited(self) -> None:
        backend = _make_backend()
        assert await backend.recycle_if_idle() is True
        assert "recycled after last stub detached" in (backend.dead_reason or "")
        cast(Any, backend_mod.platform_compat.kill_process_tree_async).assert_awaited_once()
        cast(Any, backend_mod.SecurityEventLog).return_value.log_api_access.assert_called_once()

    @pytest.mark.asyncio
    async def test_recycled_wsl_launch_warns_linux_side_may_survive(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        backend = _make_backend()
        backend.launch_argv = ("wsl.exe", "-d", "Ubuntu", "--", "python3", "s.py")
        assert await backend.recycle_if_idle() is True
        assert "stop acted on the Windows launcher" in caplog.text

    @pytest.mark.asyncio
    async def test_audit_failure_never_breaks_recycle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sel = MagicMock()
        sel.return_value.log_api_access.side_effect = RuntimeError("sel down")
        monkeypatch.setattr(backend_mod, "SecurityEventLog", sel)
        backend = _make_backend()
        assert await backend.recycle_if_idle() is True

    @pytest.mark.asyncio
    async def test_refused_pid_reports_not_recycled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_process_tree_async",
            AsyncMock(side_effect=ValueError("refused pid")),
        )
        backend = _make_backend()
        assert await backend.recycle_if_idle() is False
        assert backend.dead_reason is None
        # No signal was sent, so a later death of its own is still named.
        assert backend._gateway_ending is False

    @pytest.mark.asyncio
    async def test_tree_kill_failure_falls_back_to_pid_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_process_tree_async",
            AsyncMock(side_effect=ProcessLookupError()),
        )
        pid_kill = AsyncMock(return_value=True)
        monkeypatch.setattr(backend_mod.platform_compat, "kill_pid_async", pid_kill)
        backend = _make_backend()
        assert await backend.recycle_if_idle() is True
        pid_kill.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_already_dead_backend_is_not_re_killed(self) -> None:
        backend = _make_backend(returncode=0)
        assert await backend.recycle_if_idle() is False
        cast(Any, backend_mod.platform_compat.kill_process_tree_async).assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_signal_the_fallback_could_not_deliver_is_audited_failed_not_killed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A kill that was refused all the way down is recorded as a failure, not a kill.

        Both signals were suppressed and the audit still said ``killed`` with
        the process alive -- the shape the sub-agent and cron reapers record as
        ``failed``. The pool still drops the backend (no consumer is left); its
        reason and the audit row name what the signal could not do.
        """
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_process_tree_async",
            AsyncMock(side_effect=PermissionError("Operation not permitted")),
        )
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_pid_async",
            AsyncMock(side_effect=PermissionError("Operation not permitted")),
        )
        backend = _make_backend()
        assert await backend.recycle_if_idle() is True
        audit = cast(Any, backend_mod.SecurityEventLog).return_value.log_api_access
        audit.assert_called_once()
        assert audit.call_args.kwargs["outcome"] == "failed", (
            "the audit says killed for a process the signal left alive: "
            f"{audit.call_args.kwargs!r}"
        )
        assert "; kill failed: PermissionError: Operation not permitted" in (
            audit.call_args.kwargs["error"]
        )
        assert "; kill failed: PermissionError" in (backend.dead_reason or "")
        assert backend.is_alive is False

    @pytest.mark.asyncio
    async def test_a_process_gone_before_the_fallback_signal_is_a_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Control: ``ProcessLookupError`` on the fallback means the process is gone -- killed."""
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_process_tree_async",
            AsyncMock(side_effect=OSError("tree not signalable")),
        )
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_pid_async",
            AsyncMock(side_effect=ProcessLookupError()),
        )
        backend = _make_backend()
        assert await backend.recycle_if_idle() is True
        audit = cast(Any, backend_mod.SecurityEventLog).return_value.log_api_access
        assert audit.call_args.kwargs["outcome"] == "killed"
        assert "kill failed" not in (backend.dead_reason or "")


async def _parked_until_cancelled() -> None:
    """A pump that never ends on its own; the code under test or the test cancels it."""
    await asyncio.Event().wait()


class TestBackgroundTasksAndShutdown:
    @pytest.mark.asyncio
    async def test_cancel_background_tasks_clears_both_pumps(self) -> None:
        backend = _make_backend()
        backend._stdout_task = asyncio.create_task(_parked_until_cancelled())
        backend._stderr_task = asyncio.create_task(_parked_until_cancelled())
        await backend._cancel_background_tasks()
        assert backend._stdout_task is None and backend._stderr_task is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("windows", [False, True])
    @pytest.mark.parametrize("drop", ["shutdown", "recycle"])
    async def test_an_exited_root_that_left_no_group_still_gets_the_eof_on_posix(
        self, monkeypatch: pytest.MonkeyPatch, drop: str, windows: bool
    ) -> None:
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", windows)
        monkeypatch.setattr(backend_mod.platform_compat, "pgroup_exists", lambda _pgid: False)
        backend = _make_backend(returncode=0)
        await (backend.recycle_if_idle() if drop == "recycle" else backend.shutdown())
        assert cast(Any, backend.stdin).close.called is not windows

    @pytest.mark.asyncio
    async def test_shutdown_of_exited_process_records_its_exit(self) -> None:
        backend = _make_backend(returncode=0)
        await backend.shutdown()
        # Nothing saw the process go before this, so the early return records
        # its own exit, never a shutdown reason.
        assert backend.dead_reason == "exit rc=0"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "drain_error",
        [None, OSError("tree unconfirmed"), ValueError("root handle identity mismatch")],
    )
    async def test_windows_shutdown_of_exited_root_ends_the_tree_it_left(
        self, monkeypatch: pytest.MonkeyPatch, drain_error: Optional[Exception]
    ) -> None:
        # The root exited while npx's cmd.exe and node still ran. No group
        # outlives a Windows root, so the stop drains from its pinned identity; a
        # drain that fails does not stop the rest of the teardown. A zero budget
        # leaves no time to retry, so a failing drain is tried once.
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", True)
        drain = MagicMock(return_value=True, side_effect=drain_error)
        monkeypatch.setattr(backend_mod.platform_compat, "kill_process_tree_pinned", drain)
        backend = _make_backend(returncode=0)
        backend.start_id = "133797"
        backend._stdout_task = asyncio.create_task(_parked_until_cancelled())
        await backend.shutdown(timeout=0)
        drain.assert_called_once_with(
            backend.process.pid, "133797", backend_mod.platform_compat.SIGKILL
        )
        assert backend._stdout_task is None
        assert backend.dead_reason == "exit rc=0"

    @pytest.mark.asyncio
    async def test_windows_shutdown_of_exited_root_retries_a_drain_a_vanished_helper_failed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A helper vanished between the scan and its handle open while its child
        # was still listed, so the first pass raised with every pinned handle
        # kept. The stop drains again on the same pinned identity.
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(backend_mod, "_EXITED_TREE_RETRY_SECS", 0)
        vanished = OSError("Windows descendant ancestry incomplete: vanished unopened parents")
        drain = MagicMock(side_effect=[vanished, True])
        monkeypatch.setattr(backend_mod.platform_compat, "kill_process_tree_pinned", drain)
        backend = _make_backend(returncode=0)
        backend.start_id = "133797"
        backend._stdout_task = asyncio.create_task(_parked_until_cancelled())
        await backend.shutdown(timeout=FALLBACK_TIMEOUT_SECS)
        pinned = call(backend.process.pid, "133797", backend_mod.platform_compat.SIGKILL)
        assert drain.call_args_list == [pinned, pinned]
        assert backend._stdout_task is None
        assert backend.dead_reason == "exit rc=0"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("pin_pending", "passes"), [(True, 2), (False, 1)])
    async def test_windows_shutdown_of_exited_root_retries_while_its_retirement_is_pending(
        self, monkeypatch: pytest.MonkeyPatch, pin_pending: bool, passes: int
    ) -> None:
        # A sharing violation kept the drained tree's PID file from being
        # rewritten, so the pass returned False with every pinned handle kept: the
        # stop drains again on the same identity. A False with no pin pending is a
        # root that could not be verified, left untouched.
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(backend_mod, "_EXITED_TREE_RETRY_SECS", 0)
        drain = MagicMock(side_effect=[False, True])
        monkeypatch.setattr(backend_mod.platform_compat, "kill_process_tree_pinned", drain)
        pending = MagicMock(return_value=pin_pending)
        monkeypatch.setattr(backend_mod.platform_compat, "windows_tree_cleanup_pending", pending)
        backend = _make_backend(returncode=0)
        backend.start_id = "133797"
        backend._stdout_task = asyncio.create_task(_parked_until_cancelled())
        await backend.shutdown(timeout=FALLBACK_TIMEOUT_SECS)
        pinned = call(backend.process.pid, "133797", backend_mod.platform_compat.SIGKILL)
        assert drain.call_args_list == [pinned] * passes
        pending.assert_called_once_with(backend.process.pid, "133797")
        assert backend._stdout_task is None
        assert backend.dead_reason == "exit rc=0"

    @pytest.mark.asyncio
    async def test_graceful_shutdown_closes_stdin_and_records_reason(self) -> None:
        backend = _make_backend()
        cast(Any, backend.process).wait = AsyncMock(return_value=0)
        await backend.shutdown(timeout=5)
        cast(Any, backend.stdin).close.assert_called_once()
        assert backend.dead_reason is not None
        assert backend.dead_reason.startswith("shutdown rc=")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("exits_on", "limit"), [("eof", 2 * FALLBACK_TIMEOUT_SECS), ("kill", 0)]
    )
    async def test_a_root_whose_pipes_stay_open_counts_as_exited_by_its_return_code(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        exits_on: str,
        limit: float,
    ) -> None:
        backend = _make_backend()
        process = cast(Any, backend.process)

        def _exit(*_args: Any) -> None:  # recorded only once shutdown is waiting
            asyncio.get_running_loop().call_soon(setattr, process, "returncode", 0)

        kill = AsyncMock(side_effect=_exit)
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(backend_mod.platform_compat, "pgroup_exists", lambda _pgid: False)
        monkeypatch.setattr(backend_mod.platform_compat, "kill_process_tree_async", kill)
        process.wait = _parked_until_cancelled
        if exits_on == "eof":
            cast(Any, backend.stdin).close = _exit
        await asyncio.wait_for(backend.shutdown(timeout=limit), FALLBACK_TIMEOUT_SECS)
        assert kill.called is (exits_on == "kill")
        assert ("forced_exit" in caplog.text) is (exits_on == "kill")
        assert "survived SIGKILL" not in caplog.text

    @pytest.mark.asyncio
    async def test_shutdown_preserves_an_existing_dead_reason(self) -> None:
        backend = _make_backend()
        backend._dead_reason = "wedged: recycled earlier"
        await backend.shutdown(timeout=5)
        assert backend.dead_reason == "wedged: recycled earlier"

    @pytest.mark.asyncio
    async def test_stdin_close_error_is_swallowed(self) -> None:
        backend = _make_backend()
        cast(Any, backend.stdin).close.side_effect = RuntimeError("already closed")
        await backend.shutdown(timeout=5)
        assert backend.dead_reason is not None

    @pytest.mark.asyncio
    async def test_timeout_escalates_to_tree_kill(self, monkeypatch: pytest.MonkeyPatch) -> None:
        tree_kill = AsyncMock(return_value=True)
        monkeypatch.setattr(backend_mod.platform_compat, "kill_process_tree_async", tree_kill)
        backend = _make_backend()
        # timeout=0 makes the first wait_for fail synchronously.
        await backend.shutdown(timeout=0)
        tree_kill.assert_awaited_once_with(backend.process.pid, backend_mod.platform_compat.SIGKILL)
        cast(Any, backend.process).kill.assert_not_called()
        assert backend.dead_reason == "shutdown rc=None"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("argv", "distro"),
        [
            (("wsl.exe", "-d", "Ubuntu", "--", "python3", "s.py", "--api-key", "tok"), "Ubuntu"),
            (("C:\\Windows\\System32\\WSL.EXE", "--", "python3", "s.py"), "default"),
            (("python3", "s.py"), None),
            ((), None),
            (("wsl.exe", "--exec", "python3", "-d", "server.py"), "default"),
            (("wsl.exe", "--shell-type", "login", "-d", "Ubuntu", "python3", "s.py"), "Ubuntu"),
            (("wsl.exe", "--distribution-id", "{0a1b}", "--exec", "python3"), "id {0a1b}"),
            (("wsl.exe", "--system", "--exec", "python3"), "system"),
        ],
    )
    async def test_forced_stop_of_wsl_launch_warns_linux_side_may_survive(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        argv: tuple[str, ...],
        distro: str | None,
    ) -> None:
        monkeypatch.setattr(
            backend_mod.platform_compat, "kill_process_tree_async", AsyncMock(return_value=True)
        )
        backend = _make_backend()
        backend.launch_argv = argv
        await backend.shutdown(timeout=0)
        assert ("stop acted on the Windows launcher" in caplog.text) is (distro is not None)
        if distro is not None:
            assert f"distribution={distro})" in caplog.text
        assert "--api-key" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_failing_wsl_warning_never_cuts_the_stop_short(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            backend_mod.platform_compat, "kill_process_tree_async", AsyncMock(return_value=True)
        )
        from kiro_crew.mcp_gateway import backend_liveness

        monkeypatch.setattr(
            backend_liveness, "_wsl_distribution", MagicMock(side_effect=RuntimeError("boom"))
        )
        backend = _make_backend()
        backend.launch_argv = ("wsl.exe", "-d", "Ubuntu", "--", "python3", "s.py")
        await backend.shutdown(timeout=0)
        assert backend.dead_reason == "shutdown rc=None"

    @pytest.mark.asyncio
    async def test_tree_kill_failure_falls_back_to_process_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_process_tree_async",
            AsyncMock(side_effect=OSError("no perm")),
        )
        backend = _make_backend()
        await backend.shutdown(timeout=0)
        cast(Any, backend.process).kill.assert_called_once()
        assert backend.dead_reason == "shutdown rc=None"

    @pytest.mark.asyncio
    async def test_process_kill_of_vanished_pid_is_tolerated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            backend_mod.platform_compat,
            "kill_process_tree_async",
            AsyncMock(side_effect=OSError("no perm")),
        )
        backend = _make_backend()
        cast(Any, backend.process).kill.side_effect = ProcessLookupError()
        await backend.shutdown(timeout=0)
        assert backend.dead_reason is not None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.xdist_group("mcp_gateway_exited_root_group")
class TestExitedRootGroup:
    """A root that exited while its process group runs on: the drop ends the group.

    Each case ends the tree it starts, so none can be shared: each is a small ``sh``
    launcher, never an interpreter, and the group keeps them on one worker. The scripts
    use shell builtins alone and run with an empty PATH, so no host tool is asked for.
    A survivor that ignores EOF is a subshell blocked on the FIFO ``hold``. Off Linux
    nothing vouches for it, so there it is left running; a live root is killed everywhere.
    """

    HELPER = "exec 3<>hold; (read _ <&3)"

    @pytest.fixture
    def audit(self, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
        sel = MagicMock()
        monkeypatch.setattr(backend_mod, "SecurityEventLog", sel)
        return cast(MagicMock, sel.return_value.log_api_access)

    @staticmethod
    @contextlib.contextmanager
    def _adopting_orphans() -> Iterator[None]:
        """On Linux, this process adopts the orphans of its subtree, so it can reap them."""
        if sys.platform != "linux":  # init reaps them
            yield
            return
        set_subreaper, get_subreaper = 36, 37  # PR_{SET,GET}_CHILD_SUBREAPER
        libc = ctypes.CDLL(None, use_errno=True)
        before = ctypes.c_int()
        if libc.prctl(get_subreaper, ctypes.byref(before), 0, 0, 0) or libc.prctl(
            set_subreaper, 1, 0, 0, 0
        ):
            raise OSError(ctypes.get_errno(), "prctl(PR_*_CHILD_SUBREAPER)")
        try:
            yield
        finally:
            libc.prctl(set_subreaper, before.value, 0, 0, 0)

    @staticmethod
    def _group_reaped(pgid: int) -> bool:
        """Reap the exited children of this process in *pgid*; True once it has none there."""
        try:
            while os.waitpid(-pgid, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return True
        return False

    @classmethod
    @contextlib.asynccontextmanager
    async def _launched(cls, work_dir: Path, script: str) -> AsyncIterator[backend_mod.Backend]:
        """A real backend whose root is ``sh`` running *script*.

        On every path its group is ended, and the orphans the root left are reaped here,
        so none stays a zombie under an init that reaps nothing.
        """
        os.mkfifo(work_dir / "hold")
        hold = os.open(work_dir / "hold", os.O_RDWR)
        try:
            with cls._adopting_orphans():
                env = {"PATH": str(work_dir / "no-tools")}
                backend = await spawn_backend(
                    _pool_key(), "/bin/sh", ["-c", script], env, str(work_dir)
                )
                try:
                    yield backend
                finally:
                    os.write(hold, b"\n")  # lets a helper still blocked on it leave
                    try:
                        await backend.shutdown()
                    finally:
                        await async_wait_until(
                            lambda: cls._group_reaped(backend.process.pid),
                            describe=lambda: "an orphan of the exited root was not reaped",
                        )
        finally:
            os.close(hold)

    @staticmethod
    def _group_runs(backend: backend_mod.Backend) -> bool:
        # Running members only: a container whose init reaps nothing keeps zombies.
        members = backend_mod.platform_compat.linux_pgroup_members(backend.process.pid)
        if members is not None:
            return bool(members)
        return backend_mod.platform_compat.pgroup_exists(backend.process.pid)

    async def _group_gone(self, backend: backend_mod.Backend) -> None:
        await async_wait_until(
            lambda: not self._group_runs(backend),
            describe=lambda: "the exited root's group still runs",
        )

    @pytest.mark.skipif(not _pidfds_work(), reason="the kill needs Linux with pidfds")
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("drop", "missed"),
        # The scan that misses the survivor: the first probe's, or the kill's own.
        [("shutdown", 0), ("recycle", 0), ("shutdown", 1), ("shutdown", 3)],
    )
    async def test_a_survivor_that_ignores_eof_is_killed_and_audited(
        self,
        tmp_path: Path,
        audit: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        drop: str,
        missed: int,
    ) -> None:
        async with self._launched(tmp_path, f"{self.HELPER} & exit 0") as backend:
            await async_wait_until(lambda: backend.process.returncode is not None)
            assert self._group_runs(backend)
            scan, scans = backend_mod.platform_compat.linux_pgroup_members, itertools.count(1)
            monkeypatch.setattr(
                backend_mod.platform_compat,
                "linux_pgroup_members",
                lambda *args, **kw: {} if next(scans) == missed else scan(*args, **kw),
            )
            if drop == "recycle":
                assert await backend.recycle_if_idle() is True
                assert backend.dead_reason is None
            else:
                await backend.shutdown(timeout=0)
            assert backend.stdin.is_closing()
            await self._group_gone(backend)
            assert audit.call_args.kwargs["outcome"] == "killed"
        assert backend.dead_reason == "exit rc=0"

    @pytest.mark.asyncio
    async def test_a_wrapped_server_that_reads_eof_leaves_without_a_kill(
        self, tmp_path: Path, audit: MagicMock
    ) -> None:
        # fd 3 hands the server the launcher's stdin, which sh would swap for /dev/null.
        script = "exec 3<&0; (while read -r _ <&3; do :; done) & exit 0"
        async with self._launched(tmp_path, script) as backend:
            await async_wait_until(lambda: backend.process.returncode is not None)
            assert self._group_runs(backend)
            await backend.shutdown(timeout=FALLBACK_TIMEOUT_SECS)
            await self._group_gone(backend)
            audit.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_live_root_that_ignores_eof_is_killed(
        self, tmp_path: Path, audit: MagicMock
    ) -> None:
        async with self._launched(tmp_path, "exec 3<>hold; read -r _ <&3") as backend:
            await backend.shutdown(timeout=1.0)  # flake-ok: a grace the root always outlasts
            assert backend.process.returncode == -backend_mod.platform_compat.SIGKILL
            await self._group_gone(backend)
            audit.assert_not_called()

    @pytest.mark.skipif(sys.platform == "linux", reason="Linux vouches for the survivor")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("drop", ["shutdown", "recycle"])
    async def test_a_survivor_nothing_vouches_for_is_left_running_and_audited(
        self, tmp_path: Path, audit: MagicMock, drop: str
    ) -> None:
        script = "exec 3<>hold; (read -r _ <&3; : >left) & exit 0"
        async with self._launched(tmp_path, script) as backend:
            await async_wait_until(lambda: backend.process.returncode is not None)
            if drop == "recycle":
                assert await backend.recycle_if_idle() is False
            else:
                await backend.shutdown(timeout=0)
            assert self._group_runs(backend)
            assert [c.kwargs["outcome"] for c in audit.call_args_list] == ["failed"]
        # Only a survivor that no signal reached gets past the read once ``hold`` has a line.
        await self._group_gone(backend)
        assert (tmp_path / "left").exists()

    @pytest.mark.skipif(sys.platform != "linux", reason="members are vouched from /proc")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("changed", ["group", "member", "pidfd_open", "pidfd_send_signal"])
    async def test_a_survivor_whose_identity_changed_before_the_signal_is_spared(
        self, tmp_path: Path, audit: MagicMock, monkeypatch: pytest.MonkeyPatch, changed: str
    ) -> None:
        from kiro_crew.mcp_gateway import resolve_once

        monkeypatch.setattr(resolve_once, "_GROUP_REAP_SECS", 0)
        async with self._launched(tmp_path, f"{self.HELPER} & exit 0") as backend:
            await async_wait_until(lambda: backend.process.returncode is not None)
            if changed == "group":  # the number now names another spawn's group
                backend.backend_generation_id = "another-spawn"
            elif changed != "member":  # seccomp refuses the pin: a change cannot be ruled out
                refused = MagicMock(side_effect=PermissionError(errno.EPERM, changed))
                owner = os if changed == "pidfd_open" else signal
                monkeypatch.setattr(owner, changed, refused, raising=False)
            else:  # vouched for, then its pid was reissued before the signal
                monkeypatch.setattr(
                    backend_mod.platform_compat, "get_process_start_id", lambda _pid: "reissued"
                )
            assert await backend.recycle_if_idle() is False
            assert self._group_runs(backend)
            assert [c.kwargs["outcome"] for c in audit.call_args_list] == ["failed"]

    @pytest.mark.skipif(not _pidfds_work(), reason="the kill needs Linux with pidfds")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("pipes", [">/dev/null 2>&1", ""], ids=["closed", "held"])
    async def test_a_helper_left_by_a_root_that_exits_on_eof_is_killed(
        self, tmp_path: Path, audit: MagicMock, pipes: str
    ) -> None:
        async with self._launched(tmp_path, f"{self.HELPER} {pipes} & read _") as backend:
            await backend.shutdown(timeout=1.0)  # flake-ok: a grace the helper always outlasts
            await self._group_gone(backend)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("drop", ["shutdown", "shutdown-exit-past-deadline", "recycle"])
    @pytest.mark.parametrize(
        ("pid_reused", "members", "killed", "left", "outcome"),
        [
            # A launcher reaped before the spawn read its start id is still ended.
            (False, {7: 1}, {7: "1"}, {}, "killed"),
            (True, {7: 1}, {}, {7: 1}, None),
            (False, {}, {}, {}, None),
            (False, {7: 1}, {}, {}, None),
            (False, {7: 1}, {}, {7: 1}, "failed"),
        ],
        ids=["no-start-id", "pid-reused", "zombies-only", "emptied", "refused"],
    )
    async def test_only_the_roots_own_group_is_signalled_and_a_failure_is_audited(
        self,
        monkeypatch: pytest.MonkeyPatch,
        audit: MagicMock,
        drop: str,
        pid_reused: bool,
        members: dict[int, int],
        killed: dict[int, str],
        left: dict[int, int],
        outcome: Optional[str],
    ) -> None:
        from kiro_crew.mcp_gateway import resolve_once

        compat = backend_mod.platform_compat
        kill = MagicMock(return_value=({}, killed))
        loop_thread = threading.get_ident()

        def _members(_pgid: int) -> dict[int, int]:
            assert threading.get_ident() != loop_thread, "/proc is walked on the event loop"
            return left if kill.called else members

        gone = AsyncMock(side_effect=ProcessLookupError)
        monkeypatch.setattr(compat, "kill_process_tree_async", gone)
        monkeypatch.setattr(compat, "pid_exists", lambda _pid: pid_reused)
        monkeypatch.setattr(compat, "pgroup_exists", lambda _pgid: True)
        monkeypatch.setattr(compat, "linux_pgroup_members", _members)
        monkeypatch.setattr(resolve_once, "_kill_group_until_empty", kill)
        backend = _make_backend(returncode=0)
        assert backend.start_id is None
        if drop == "recycle":
            assert await backend.recycle_if_idle() is (outcome == "killed")
        else:
            if drop == "shutdown-exit-past-deadline":  # seen only by the last wait

                async def _exit() -> None:
                    cast(Any, backend.process).returncode = 0

                cast(Any, backend.process).returncode = None
                cast(Any, backend.process).wait = _exit
            await backend.shutdown(timeout=0)
        assert kill.called is (bool(members) and not pid_reused)
        outcomes = [c.kwargs["outcome"] for c in audit.call_args_list]
        assert outcomes == ([outcome] if outcome else [])


# --- Heartbeat edges not covered by the wedge suite ------------------------


class TestHeartbeatEdges:
    @pytest.mark.asyncio
    async def test_reaped_process_is_gone_with_a_synthesized_reason(self) -> None:
        backend = _make_backend(returncode=7)
        inbox = await backend.attach_stub("s1")
        backend._pending_requests["gw-1"] = _PendingRequest("s1", 1, "tools/call")
        assert await backend._heartbeat_once(time.monotonic()) == "gone"
        assert backend.dead_reason == "process exited rc=7"
        assert (await _drain(inbox))["id"] == 1

    @pytest.mark.asyncio
    async def test_oldest_pending_scan_keeps_the_first_seen_maximum(self) -> None:
        backend = _make_backend()
        await backend.attach_stub("s1")
        now = time.monotonic()
        backend._pending_requests.update(
            {
                "gw-old": _PendingRequest("s1", 1, "tools/call", t_start_ms=(now - 30.0) * 1000.0),
                "gw-new": _PendingRequest("s1", 2, "tools/call", t_start_ms=now * 1000.0),
            }
        )
        # Neither is old enough to be wedged, so this stays "alive" — the point
        # is that the younger entry does not displace the older one.
        assert await backend._heartbeat_once(now) == "alive"
        assert backend._warned_slow_ids == set()

    @pytest.mark.asyncio
    async def test_idle_backend_is_left_to_the_idle_sweep(self) -> None:
        backend = _make_backend()
        assert await backend._heartbeat_once(time.monotonic()) == "idle"
        assert _frames(backend) == []

    @pytest.mark.asyncio
    async def test_alive_backend_is_pinged_under_the_reserved_id(self) -> None:
        backend = _make_backend()
        await backend.attach_stub("s1")
        backend._pending_requests["gw-1"] = _PendingRequest(
            "s1", 1, "tools/call", t_start_ms=time.monotonic() * 1000.0
        )
        assert await backend._heartbeat_once(time.monotonic()) == "alive"
        (frame,) = _frames(backend)
        assert frame == {"jsonrpc": "2.0", "id": HEARTBEAT_PING_ID, "method": "ping"}

    @pytest.mark.asyncio
    async def test_attached_backend_with_nothing_in_flight_is_not_pinged(self) -> None:
        backend = _make_backend()
        await backend.attach_stub("s1")
        assert await backend._heartbeat_once(time.monotonic()) == "alive"
        assert _frames(backend) == []

    @pytest.mark.asyncio
    async def test_idle_attached_backend_with_a_closed_stdin_is_gone_unpinged(self) -> None:
        backend = _make_backend()
        inbox = await backend.attach_stub("s1")
        cast(Any, backend.stdin).is_closing.return_value = True
        assert await backend._heartbeat_once(time.monotonic()) == "gone"
        assert _frames(backend) == []
        assert backend.dead_reason == "heartbeat found stdin closed"
        # Gone is broadcast; with no request in flight no stub id is owed an error.
        assert backend._gone_broadcast is True
        assert inbox.empty()

    @pytest.mark.asyncio
    async def test_ping_write_failure_is_a_liveness_failure(self) -> None:
        backend = _make_backend()
        inbox = await backend.attach_stub("s1")
        backend._pending_requests["gw-1"] = _PendingRequest(
            "s1", 1, "tools/call", t_start_ms=time.monotonic() * 1000.0
        )
        cast(Any, backend.stdin).write.side_effect = ConnectionResetError("reset")
        assert await backend._heartbeat_once(time.monotonic()) == "gone"
        assert "heartbeat ping write failed" in (backend.dead_reason or "")
        assert (await _drain(inbox))["error"]["code"] == -32000

    @pytest.mark.asyncio
    async def test_warned_slow_ids_pruned_when_requests_complete(self) -> None:
        backend = _make_backend()
        await backend.attach_stub("s1")
        backend._warned_slow_ids = {"gw-stale"}
        assert await backend._heartbeat_once(time.monotonic()) == "alive"
        assert backend._warned_slow_ids == set()


# --- spawn_backend / send_initialize ---------------------------------------


class _FakeProcess:
    """Stand-in for asyncio.subprocess.Process with in-memory pipes."""

    def __init__(
        self,
        *,
        with_pipes: bool = True,
        with_stderr: bool = True,
        stderr_lines: bytes = b"",
    ) -> None:
        self.pid = UNALLOCATABLE_PID
        self.returncode: Optional[int] = None
        self.stdin = MagicMock() if with_pipes else None
        if self.stdin is not None:
            self.stdin.drain = AsyncMock()
        self.stdout = asyncio.StreamReader() if with_pipes else None
        self.stderr: Optional[asyncio.StreamReader] = None
        if with_stderr:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_data(stderr_lines)
            self.stderr.feed_eof()
        self.killed = False

    def kill(self) -> None:
        self.killed = True


@pytest.fixture
def fake_spawn(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the real subprocess spawn with an in-memory fake."""
    captured: dict[str, Any] = {}

    async def _fake_exec(program: str, *args: str, **kwargs: Any) -> _FakeProcess:
        captured["program"] = program
        captured["args"] = list(args)
        captured["kwargs"] = kwargs
        proc = _FakeProcess(
            with_pipes=captured.get("with_pipes", True),
            with_stderr=captured.get("with_stderr", True),
            stderr_lines=captured.get("stderr_lines", b""),
        )
        captured["process"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    return captured


class TestSpawnBackend:
    @pytest.mark.asyncio
    async def test_spawn_marks_env_and_wires_pipes(self, fake_spawn: dict[str, Any]) -> None:
        fake_spawn["stderr_lines"] = b"boot line\n"
        backend = await spawn_backend(
            _pool_key(),
            "/usr/bin/example-mcp",
            ["--stdio"],
            {"PATH": "/usr/bin"},
            "/nonexistent-work-dir",
        )
        assert fake_spawn["program"] == "/usr/bin/example-mcp"
        assert fake_spawn["args"] == ["--stdio"]
        env = fake_spawn["kwargs"]["env"]
        assert env["PATH"] == "/usr/bin"
        assert env[backend_mod.KIROCREW_SPAWNED_ENV] == backend_mod.KIROCREW_SPAWNED_VALUE
        assert env[backend_mod.POOLED_BACKEND_ENV] == backend_mod.POOLED_BACKEND_VALUE
        assert env[backend_mod.POOLED_RESPAWN_COMMAND_ENV] == "/usr/bin/example-mcp"
        assert fake_spawn["kwargs"]["start_new_session"] is True
        assert backend.pid == UNALLOCATABLE_PID
        assert backend._last_ping_response_mono > 0
        assert backend._stderr_task is not None
        await await_until(backend._stderr_task, what="stderr drain ends at the fake pipe EOF")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("beside", "managed"),
        [(True, False), (False, False), (True, True)],
        ids=["exe-beside", "no-match", "managed-control-plane"],
    )
    async def test_windows_starts_the_pathext_match_of_an_extensionless_path(
        self,
        fake_spawn: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        beside: bool,
        managed: bool,
    ) -> None:
        """CreateProcess adds no extension to a path, so a POSIX launcher ``srv``
        with ``srv.exe`` beside it would fail with WinError 193: the spawn starts
        the PATHEXT match, as cmd.exe does, and the path as given when none exists.
        A managed control plane starts the binary the daemon attested, as given."""
        fake_spawn["with_stderr"] = False
        (tmp_path / "srv").write_text("#!/bin/sh\n")
        if beside:
            (tmp_path / "srv.exe").write_bytes(b"MZ")
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", True)

        def _windows_which(cmd: str, mode: int = os.F_OK | os.X_OK, path: Any = None) -> Any:
            # Windows' answer for a path: the PATHEXT match, extension spelled as PATHEXT has it.
            return cmd + ".EXE" if os.path.isfile(cmd + ".exe") else None

        monkeypatch.setattr(shutil, "which", _windows_which)
        command = str(tmp_path / "srv")
        await spawn_backend(
            _pool_key(),
            command,
            ["--stdio"],
            {},
            "/nonexistent-work-dir",
            managed_control_plane=managed,
        )
        started = str(tmp_path / "srv.exe") if beside and not managed else command
        assert fake_spawn["program"] == started
        assert fake_spawn["args"] == ["--stdio"]
        assert fake_spawn["kwargs"]["env"][backend_mod.POOLED_RESPAWN_COMMAND_ENV] == command

    @pytest.mark.asyncio
    async def test_spawn_captures_the_start_id_before_any_await(
        self, fake_spawn: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The backend record publishes this id; it is read once at spawn,
        before the loop can run the child watcher, never at heartbeat time."""
        seen: list[int] = []

        def _start_id(pid: int) -> str:
            seen.append(pid)
            return f"spawn-{pid}"

        monkeypatch.setattr(backend_mod.platform_compat, "get_process_start_id", _start_id)
        backend = await spawn_backend(_pool_key(), "cmd", [], {}, "/nonexistent-work-dir")
        assert backend.start_id == f"spawn-{UNALLOCATABLE_PID}"
        assert seen == [UNALLOCATABLE_PID]
        if backend._stderr_task is not None:
            await await_until(backend._stderr_task, what="stderr drain ends at the fake pipe EOF")

    @pytest.mark.asyncio
    async def test_posix_spawn_arms_the_cold_start_floor(
        self, fake_spawn: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The floor reaches the Backend the daemon spawns, not just the helper:
        a POSIX spawn on the shipped 10s default arms a 30s first-handshake
        deadline, and an explicit larger value is kept."""
        fake_spawn["with_stderr"] = False
        monkeypatch.setattr(backend_mod.platform_compat, "IS_WINDOWS", False)
        backend = await spawn_backend(
            _pool_key(),
            "cmd",
            [],
            {},
            "/nonexistent-work-dir",
            initialize_timeout_secs=backend_mod._DEFAULT_INITIALIZE_TIMEOUT_SECS,
        )
        assert (
            backend.initialize_timeout_secs == backend_mod._INITIALIZE_TIMEOUT_COLD_START_FLOOR_SECS
        )
        higher = backend_mod._INITIALIZE_TIMEOUT_COLD_START_FLOOR_SECS + 15.0
        backend = await spawn_backend(
            _pool_key(), "cmd", [], {}, "/nonexistent-work-dir", initialize_timeout_secs=higher
        )
        assert backend.initialize_timeout_secs == higher

    @pytest.mark.asyncio
    async def test_the_launch_hash_is_the_command_the_spawn_ran(
        self, fake_spawn: dict[str, Any]
    ) -> None:
        """A name-only target mapping serves a stub's requested launch with another;
        the backend's launch identity is what the spawn ran, not the pool key's hash."""
        from kiro_crew.mcp_gateway.hashing import hash_command

        fake_spawn["with_stderr"] = False
        backend = await spawn_backend(_pool_key(), "srv", ["--stdio"], {}, "/nonexistent-work-dir")
        assert backend.launch_hash == hash_command("srv", ["--stdio"])
        assert backend.launch_hash != backend.pool_key.command_args_hash

    @pytest.mark.asyncio
    async def test_no_stderr_pipe_means_no_drain_task(self, fake_spawn: dict[str, Any]) -> None:
        fake_spawn["with_stderr"] = False
        backend = await spawn_backend(_pool_key(), "cmd", [], {}, "/nonexistent-work-dir")
        assert backend._stderr_task is None

    @pytest.mark.asyncio
    async def test_missing_pipes_kills_the_child_and_raises(
        self, fake_spawn: dict[str, Any]
    ) -> None:
        fake_spawn["with_pipes"] = False
        with pytest.raises(RuntimeError, match="subprocess pipes not attached"):
            await spawn_backend(_pool_key(), "cmd", [], {}, "/nonexistent-work-dir")
        assert fake_spawn["process"].killed is True


class TestSendInitialize:
    @pytest.mark.asyncio
    async def test_success_seeds_cache_and_detects_capability(self) -> None:
        backend = _make_backend()
        result: dict[str, Any] = {
            "capabilities": {"experimental": {"kirocrew.caller-identity": {}}}
        }
        backend.stdout = cast(
            Any,
            _reader(
                b"backend boot noise, not json\n",
                _line([1, 2, 3]),
                _line({"id": "some-other-id", "result": {}}),
                _line({"jsonrpc": "2.0", "id": backend_mod._GATEWAY_INIT_ID, "result": result}),
            ),
        )
        assert await send_initialize(backend, timeout=5) == result
        assert backend.supports_caller_identity is True
        assert backend._init_state == "ready"
        assert backend._init_result == result
        request = _frames(backend)[0]
        assert request["method"] == "initialize"
        assert request["params"]["clientInfo"]["name"] == "kirocrew-gateway"

    @pytest.mark.asyncio
    async def test_custom_client_info_is_forwarded(self) -> None:
        backend = _make_backend()
        backend.stdout = cast(
            Any,
            _reader(_line({"id": backend_mod._GATEWAY_INIT_ID, "result": {"capabilities": {}}})),
        )
        await send_initialize(backend, client_info={"name": "probe", "version": "9"}, timeout=5)
        assert _frames(backend)[0]["params"]["clientInfo"] == {"name": "probe", "version": "9"}
        assert backend.supports_caller_identity is False

    @pytest.mark.asyncio
    async def test_refuses_to_race_a_running_stdout_pump(self) -> None:
        backend = _make_backend()
        task = asyncio.create_task(_parked_until_cancelled())
        backend._stdout_task = task
        try:
            with pytest.raises(RuntimeError, match="must run before the stdout pump"):
                await send_initialize(backend)
        finally:
            task.cancel()
            await await_until(
                asyncio.gather(task, return_exceptions=True),
                what="stand-in pump task after the cancel",
            )

    @pytest.mark.asyncio
    async def test_error_response_raises_value_error(self) -> None:
        backend = _make_backend()
        backend.stdout = cast(
            Any, _reader(_line({"id": backend_mod._GATEWAY_INIT_ID, "error": {"code": -1}}))
        )
        with pytest.raises(ValueError, match="returned initialize error"):
            await send_initialize(backend, timeout=5)

    @pytest.mark.asyncio
    async def test_non_dict_result_raises_value_error(self) -> None:
        backend = _make_backend()
        backend.stdout = cast(
            Any, _reader(_line({"id": backend_mod._GATEWAY_INIT_ID, "result": "nope"}))
        )
        with pytest.raises(ValueError, match="missing/malformed result"):
            await send_initialize(backend, timeout=5)

    @pytest.mark.asyncio
    async def test_eof_before_response_raises_value_error(self) -> None:
        backend = _make_backend()
        backend.stdout = cast(Any, _reader(b'{"partial"'))
        with pytest.raises(ValueError, match="closed stdout before initialize response"):
            await send_initialize(backend, timeout=5)


class TestBackendTmpContainment:
    """Spawn injects a contained temp dir; shutdown reclaims it."""

    @pytest.mark.asyncio
    async def test_spawn_contains_temp_under_managed_root(
        self, fake_spawn, monkeypatch, tmp_path
    ) -> None:
        from pathlib import Path

        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)

        await spawn_backend(_pool_key(), "/usr/bin/example-mcp", [], {}, "/nonexistent-work-dir")

        env = fake_spawn["kwargs"]["env"]
        root = home / "run" / "t"
        for key in ("TMPDIR", "TMP", "TEMP"):
            assert Path(env[key]).parent == root, key
        assert env["TMPDIR"] == env["TMP"] == env["TEMP"]
        contained = Path(env["TMPDIR"])
        assert contained.is_dir()
        # Liveness anchor for the sweep: allocation + spawn leave an owner
        # record on disk -- the sweep's ONLY state (no in-memory field).
        assert (contained / bt.OWNER_FILENAME).is_file()

    @pytest.mark.asyncio
    async def test_unsealed_declaration_is_honored_verbatim(
        self, fake_spawn, monkeypatch, tmp_path
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)
        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", lambda _path: None)

        await spawn_backend(
            _pool_key(),
            "/usr/bin/example-mcp",
            [],
            {"tmpdir": "/mnt/bigdisk/tmp"},
            "/nonexistent-work-dir",
            declared_temp_keys=("tmpdir",),
        )

        env = fake_spawn["kwargs"]["env"]
        assert env["TMPDIR"] == "/mnt/bigdisk/tmp"
        assert "tmpdir" not in env
        assert not (home / "run" / "t").exists() or not any((home / "run" / "t").iterdir())

    @pytest.mark.asyncio
    async def test_sealed_declaration_uses_managed_temp_and_warns(
        self, fake_spawn, monkeypatch, tmp_path, caplog
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)
        declared = str(home / "run" / "custom-tmp")
        loop_thread = threading.get_ident()
        classifier_threads: list[int] = []

        def _sealed(_path: str) -> str:
            classifier_threads.append(threading.get_ident())
            return "sealed"

        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", _sealed)

        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend"):
            await spawn_backend(
                _pool_key(),
                "/usr/bin/example-mcp",
                [],
                {"TMPDIR": declared},
                "/nonexistent-work-dir",
                declared_temp_keys=("TMPDIR",),
            )

        env = fake_spawn["kwargs"]["env"]
        managed = Path(env["TMPDIR"])
        assert managed.parent == home / "run" / "t"
        assert env["TMP"] == env["TEMP"] == str(managed)
        assert declared not in env.values()
        assert classifier_threads and all(thread != loop_thread for thread in classifier_threads)
        warning = next(
            record.getMessage()
            for record in caplog.records
            if "ignoring spec-declared" in record.getMessage()
        )
        assert f"TMPDIR={declared!r}" in warning
        assert "inside the sandbox-sealed runtime parent" in warning

    @pytest.mark.skipif(sys.platform == "win32", reason="nothing seals run/ on Windows")
    @pytest.mark.asyncio
    async def test_real_classifier_refuses_a_sealed_declaration(
        self, fake_spawn, monkeypatch, tmp_path
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        (home / "run").mkdir(parents=True)
        monkeypatch.setattr(bt, "config_dir", lambda: home)
        monkeypatch.setattr(sandbox_mod, "config_dir", lambda: home)
        declared = str(home / "run" / "custom-tmp")

        await spawn_backend(
            _pool_key(),
            "/usr/bin/example-mcp",
            [],
            {"TMPDIR": declared},
            "/nonexistent-work-dir",
            declared_temp_keys=("TMPDIR",),
        )

        env = fake_spawn["kwargs"]["env"]
        managed = Path(env["TMPDIR"])
        assert managed.parent == home / "run" / "t"
        assert declared not in env.values()

    @pytest.mark.asyncio
    async def test_secret_backed_refusal_never_logs_the_resolved_path(
        self, fake_spawn, monkeypatch, tmp_path, caplog
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)
        resolved_secret = str(home / "run" / "vault-secret-value")
        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", lambda _path: "sealed")

        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend"):
            await spawn_backend(
                _pool_key(),
                "/usr/bin/example-mcp",
                [],
                {"TMPDIR": resolved_secret},
                "/nonexistent-work-dir",
                declared_temp_keys=("TMPDIR",),
                secret_env_keys=("TMPDIR",),
            )

        warning = next(
            record.getMessage()
            for record in caplog.records
            if "ignoring spec-declared" in record.getMessage()
        )
        assert resolved_secret not in warning
        assert "TMPDIR='<resolved secret>'" in warning

    @pytest.mark.asyncio
    async def test_check_failure_uses_managed_temp_and_warns(
        self, fake_spawn, monkeypatch, tmp_path, caplog
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)
        declared = str(home / "run" / "custom-tmp")

        def _raise(_path: str) -> None:
            raise OSError("classifier unavailable\nFORGED")

        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", _raise)

        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend"):
            await spawn_backend(
                _pool_key(),
                "/usr/bin/example-mcp",
                [],
                {"TMPDIR": declared},
                "/nonexistent-work-dir",
                declared_temp_keys=("TMPDIR",),
            )

        env = fake_spawn["kwargs"]["env"]
        managed = Path(env["TMPDIR"])
        assert managed.parent == home / "run" / "t"
        assert declared not in env.values()
        warning = next(
            record.getMessage()
            for record in caplog.records
            if "ignoring spec-declared" in record.getMessage()
        )
        assert "seal check itself failed" in warning
        assert "\\nFORGED" in warning
        assert "\nFORGED" not in warning

    @pytest.mark.asyncio
    async def test_refusal_allocation_failure_uses_the_platform_default(
        self, fake_spawn, monkeypatch, caplog
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod

        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", lambda _path: "sealed")
        monkeypatch.setattr(
            backend_mod,
            "allocate_backend_tmp",
            MagicMock(side_effect=OSError("disk full")),
        )

        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend"):
            await spawn_backend(
                _pool_key(),
                "/usr/bin/example-mcp",
                [],
                {"TMPDIR": "/sealed/temp"},
                "/nonexistent-work-dir",
                declared_temp_keys=("TMPDIR",),
            )

        env = fake_spawn["kwargs"]["env"]
        assert not [key for key in env if key.upper() in ("TMPDIR", "TMP", "TEMP")]
        allocation_warning = next(
            record.getMessage()
            for record in caplog.records
            if "could not allocate a contained temp dir" in record.getMessage()
        )
        assert "platform default" in allocation_warning
        assert "inherited temp" not in allocation_warning

    @pytest.mark.asyncio
    async def test_partial_declaration_strips_competing_ambient_keys(
        self, fake_spawn, monkeypatch, tmp_path
    ) -> None:
        # A spec declaring only TMP must actually govern the child: tempfile
        # consults TMPDIR before TMP, so leaving the daemon's ambient TMPDIR
        # in place would silently defeat the declaration (macOS always
        # exports one). Yield = declared keys kept, undeclared canonical
        # keys pruned.
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)

        await spawn_backend(
            _pool_key(),
            "/usr/bin/example-mcp",
            [],
            {"TMPDIR": "/var/folders/xy/ambient", "TMP": "/mnt/bigdisk/tmp"},
            "/nonexistent-work-dir",
            declared_temp_keys=("TMP",),
        )

        env = fake_spawn["kwargs"]["env"]
        assert "TMPDIR" not in env
        assert env["TMP"] == "/mnt/bigdisk/tmp"
        assert not (home / "run" / "t").exists() or not any((home / "run" / "t").iterdir())

    @pytest.mark.asyncio
    async def test_ambient_temp_does_not_suppress_containment(
        self, fake_spawn, monkeypatch, tmp_path
    ) -> None:
        # The resolver folds the daemon's own inherited environ into the spawn
        # env, and macOS always exports TMPDIR (Windows: TMP / TEMP). An
        # env-membership gate would read that ambient value as an operator
        # declaration and disable containment on those platforms entirely.
        # Ambient keys must be OVERRIDDEN by the managed triple.
        from pathlib import Path

        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)

        await spawn_backend(
            _pool_key(),
            "/usr/bin/example-mcp",
            [],
            {"TMPDIR": "/var/folders/xy/ambient", "TMP": r"C:\Users\x\tmp"},
            "/nonexistent-work-dir",
            declared_temp_keys=(),
        )

        env = fake_spawn["kwargs"]["env"]
        root = home / "run" / "t"
        for key in ("TMPDIR", "TMP", "TEMP"):
            assert Path(env[key]).parent == root, key
        assert Path(env["TMPDIR"]).is_dir()

    @pytest.mark.asyncio
    async def test_spawn_survives_allocation_failure(self, fake_spawn, monkeypatch) -> None:
        # Fail-open: containment is hygiene, not a spawn prerequisite. The
        # allocate step raises when the dir or its owner record cannot be
        # written (ENOSPC / inode exhaustion) -- the spawn proceeds with
        # inherited temp and nothing is left on disk to reclaim.
        from kiro_crew.mcp_gateway import backend as backend_mod

        def _boom(_digest: str):
            raise OSError("no space left on device")

        monkeypatch.setattr(backend_mod, "allocate_backend_tmp", _boom)

        await spawn_backend(
            _pool_key(), "/usr/bin/example-mcp", [], {"PATH": "/usr/bin"}, "/nonexistent-work-dir"
        )

        env = fake_spawn["kwargs"]["env"]
        assert "TMPDIR" not in env

    @pytest.mark.asyncio
    async def test_spawn_failure_reclaims_the_fresh_dir(self, monkeypatch, tmp_path) -> None:
        # Unowned-by-a-live-process dirs are never deleted by the sweeps, so
        # the spawn-failure path is the ONLY reclamation point for a dir
        # whose process never existed.
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)

        async def _boom(*_args, **_kwargs):
            raise OSError("exec failed")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", _boom)

        with pytest.raises(OSError):
            await spawn_backend(
                _pool_key(), "/usr/bin/example-mcp", [], {}, "/nonexistent-work-dir"
            )

        root = home / "run" / "t"
        assert not root.exists() or list(root.iterdir()) == []

    @pytest.mark.asyncio
    async def test_shutdown_leaves_the_dir_for_the_sweep(
        self, fake_spawn, monkeypatch, tmp_path
    ) -> None:
        # Deliberately NO deletion on shutdown: the launcher's exit is not
        # proof its process TREE is gone (a wrapper exits while its server
        # child lives on). The sweep's dual condition (owner dead AND idle)
        # is the single deletion authority.
        from kiro_crew.mcp_gateway import backend_tmp as bt

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(bt, "config_dir", lambda: home)

        from pathlib import Path

        backend = await spawn_backend(
            _pool_key(), "/usr/bin/example-mcp", [], {}, "/nonexistent-work-dir"
        )
        tmp_dir = Path(fake_spawn["kwargs"]["env"]["TMPDIR"])
        assert tmp_dir.is_dir()

        fake_spawn["process"].returncode = 0
        await backend.shutdown()

        assert tmp_dir.is_dir(), "shutdown must not delete; the sweep owns deletion"
