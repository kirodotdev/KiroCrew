"""A daemon something stopped is replaced in seconds; one that is only busy never is.

The daemon here is a real child process, stopped and continued by real signals. The
gateway's wait between two readings is the only thing made short.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import struct
import sys
from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest
import pytest_asyncio

from kiro_crew import platform_compat_stopped as stopped
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway import manager as mgr
from kiro_crew.mcp_gateway import manager_http_regrant, manager_stopped_fabric
from kiro_crew.testing.wait import async_wait_until, finished

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="stops with SIGSTOP")

_IDLE = "import sys; sys.stdout.write('up\\n'); sys.stdout.flush(); sys.stdin.read()"
#: As the daemon, which handles SIGTERM: one sent while it is stopped does not end it. With
#: the default action macOS ends it there, and two reapers race for its exit status.
_HOLDS_TERM = f"import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); {_IDLE}"
_BUSY = "import sys; sys.stdout.write('up\\n'); sys.stdout.flush()\nwhile True: pass"


@pytest_asyncio.fixture
async def children() -> AsyncIterator[Any]:
    made: list[asyncio.subprocess.Process] = []

    async def start(code: str = _IDLE) -> asyncio.subprocess.Process:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            code,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        made.append(child)
        assert child.stdout is not None
        await finished(child.stdout.readline(), "the child starts")
        return child

    yield start
    for child in made:
        if child.returncode is None:
            child.kill()  # lands on a stopped process too
            await finished(child.wait(), "the child ends")


def _manager(tmp_path: Any, child: Any = None) -> mgr.GatewayManager:
    m = mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock"))
    m._process = child
    return m


async def _stop(child: Any) -> None:
    os.kill(child.pid, signal.SIGSTOP)
    await async_wait_until(lambda: stopped.process_is_stopped(child.pid), describe=lambda: "T")


@posix_only
@pytest.mark.asyncio
async def test_only_a_stopped_process_reads_as_stopped(children) -> None:
    idle, busy = await children(), await children(_BUSY)
    assert not stopped.process_is_stopped(idle.pid) and not stopped.process_is_stopped(busy.pid)
    await _stop(busy)
    os.kill(busy.pid, signal.SIGCONT)
    await async_wait_until(lambda: not stopped.process_is_stopped(busy.pid))
    assert not any(stopped.process_is_stopped(pid) for pid in (0, -1, None, True, "1", 2**30))


@pytest.mark.skipif(sys.platform != "win32", reason="NtSuspendProcess")
@pytest.mark.asyncio
async def test_a_suspended_windows_process_reads_as_stopped(children) -> None:
    child = await children(_BUSY)
    assert not stopped.process_is_stopped(child.pid)
    handle = ctypes.windll.kernel32.OpenProcess(0x0800, False, child.pid)  # type: ignore[attr-defined]
    try:
        assert ctypes.windll.ntdll.NtSuspendProcess(handle) == 0  # type: ignore[attr-defined]
        await async_wait_until(lambda: stopped.process_is_stopped(child.pid))
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="the 64-bit layout")
@pytest.mark.parametrize(
    "threads, answer",
    [([(5, 5)] * 3, True), ([(5, 5), (5, 6)], False), ([(5, 5), (2, 5)], False), ([], False)],
    ids=["all-suspended", "one-waits", "one-runs", "none"],
)
def test_the_windows_table_counts_every_thread(threads, answer) -> None:
    sizes = [stopped._THREADS_OFFSET + stopped._THREAD_SIZE * n for n in (1, len(threads))]
    buf = ctypes.create_string_buffer(sum(sizes))
    other = stopped._SystemProcessEntry.from_buffer(buf, 0)
    other.NextEntryOffset, other.NumberOfThreads, other.UniqueProcessId = sizes[0], 1, 4
    entry = stopped._SystemProcessEntry.from_buffer(buf, sizes[0])
    entry.NumberOfThreads, entry.UniqueProcessId = len(threads), 4242
    first = sizes[0] + stopped._THREADS_OFFSET + stopped._THREAD_STATE_OFFSET
    for n, state in enumerate(threads):
        struct.pack_into("<II", buf, first + n * stopped._THREAD_SIZE, *state)
    assert stopped._stopped_in_table(buf, 4242) is answer
    assert stopped._stopped_in_table(buf, 4) is False
    assert stopped._stopped_in_table(buf, 9) is False


@posix_only
@pytest.mark.asyncio
async def test_a_stopped_daemon_is_killed_without_the_three_cycles_or_the_grace(
    children, tmp_path, monkeypatch
) -> None:
    """The ping interval and the grace stay at their real 30 s and 25 s."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    monkeypatch.setattr(manager_stopped_fabric, "_CHECK_SECS", 0.0)
    child = await children(_HOLDS_TERM)
    m = _manager(tmp_path, child)
    reaped: list[str] = []

    async def reap(reason: str) -> None:
        reaped.append(reason)
        m._stopping = True  # one replacement is enough; no real daemon is spawned

    async def silent(**_kw: Any) -> None:
        return None

    monkeypatch.setattr(m, "_reap_orphaned_backends", reap)
    monkeypatch.setattr(m, "_ping_payload", silent)
    await _stop(child)
    await finished(m._run_watchdog(), "the stopped daemon is replaced")
    assert child.returncode == -signal.SIGKILL and len(reaped) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "readings, pongs, verdict",
    [
        ("SSSSS", [None], True),
        ("SSSRSSSR", [], False),
        ("SSSSR", [None], False),
        ("SSSSR", [{"type": "pong"}], False),
        ("RRRRR", [], False),
    ],
    ids=["stopped", "continued", "continued-at-the-ping", "it-answers", "busy-and-silent"],
)
async def test_what_counts_as_stopped(tmp_path, monkeypatch, readings, pongs, verdict) -> None:
    left, answers = list(readings), list(pongs)
    monkeypatch.setattr(manager_stopped_fabric, "_CHECK_SECS", 0.0)
    m = _manager(tmp_path)

    def read(_pid: Any) -> bool:
        if len(left) == 1:
            m._stopping = True  # the last one: the wait ends whatever its length
        return left.pop(0) == "S"

    async def ping(**_kw: Any) -> Any:
        return answers.pop(0)

    monkeypatch.setattr(manager_stopped_fabric, "process_is_stopped", read)
    monkeypatch.setattr(m, "_ping_payload", ping)
    dead = await finished(manager_stopped_fabric.wait_watching(m, 3600.0), "the wait")
    assert bool(dead) is verdict and not left and not answers


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", ["0", "1"])
async def test_a_silent_daemon_that_runs_keeps_the_three_cycles_and_the_grace(
    children, tmp_path, monkeypatch, fabric
) -> None:
    """At full CPU and answering no ping at all: as on main, with the switch on or off."""
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, fabric)
    monkeypatch.setattr(mgr, "_LIVENESS_PING_INTERVAL_SECS", 0.0)
    child = await children(_BUSY)
    m = _manager(tmp_path, child)
    asked: list[Any] = []

    async def silent(*, timeout: Any = None) -> None:
        asked.append(timeout)

    monkeypatch.setattr(m, "_ping_payload", silent)
    reason = await finished(m._liveness_probe_loop(), "the verdict")
    assert "zombie detected" in reason
    assert asked == [None, mgr._LIVENESS_ESCALATED_TIMEOUT_SECS] * 3
    assert manager_http_regrant.zombie_grace_secs(child.pid, 25.0) == 25.0


@posix_only
@pytest.mark.asyncio
async def test_with_the_switch_off_a_stopped_daemon_is_not_looked_for(
    children, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    child = await children()
    await _stop(child)
    slept: list[float] = []

    async def sleep(secs: float) -> None:
        slept.append(secs)

    monkeypatch.setattr(manager_http_regrant, "asyncio", SimpleNamespace(sleep=sleep))
    m = _manager(tmp_path, child)
    assert await manager_http_regrant.wait_between_pings(m, 30.0) == ""
    assert slept == [30.0]
    assert manager_http_regrant.zombie_grace_secs(child.pid, 25.0) == 25.0
