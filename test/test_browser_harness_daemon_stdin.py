"""The Linux daemon start's stdin hand-off under cancellation.

The relay URL's socket is made and closed off the event loop, and a cancel at either
step neither leaks the descriptor nor leaves the daemon it spawned running. Every
spawn here is a stand-in.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.browser_harness import supervisor
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.testing.wait import await_until, default_timeout

pytestmark = pytest.mark.skipif(
    not supervisor.platform_compat.IS_LINUX, reason="the stdin hand-off is Linux's"
)


@pytest.fixture
def stopped(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record every child the supervisor stops instead of signalling anything."""
    seen: list[Any] = []

    async def _stop(proc: Any) -> None:
        seen.append(proc)

    monkeypatch.setattr(supervisor, "_stop_process", _stop)
    return seen


def _starting(tmp_path: Path, spawn: Any) -> asyncio.Task[Any]:
    sup = HarnessSupervisor(tmp_path, base_env={})
    sup._spawn = spawn  # type: ignore[method-assign]
    sup._shutdown_stray_daemon = lambda: asyncio.sleep(0)  # type: ignore[method-assign]
    sup._daemon_env = lambda: {}  # type: ignore[method-assign]
    return asyncio.ensure_future(sup._start_daemon(Path("python"), "http://relay"))


def _open_fds() -> set[str]:
    return set(os.listdir("/dev/fd"))


@pytest.mark.asyncio
async def test_a_cancel_during_the_socket_setup_waits_for_it_and_closes_its_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped: list[Any]
) -> None:
    loop, entered, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
    threads: list[int] = []
    spawned: list[list[str]] = []
    real_setup = supervisor.relay_url_stdin

    def _setup(url: str) -> int:
        threads.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        release.wait(default_timeout())
        return real_setup(url)

    async def _spawn(argv: list[str], **kw: Any) -> Any:
        spawned.append(argv)

    monkeypatch.setattr(supervisor, "relay_url_stdin", _setup)
    before = _open_fds()
    task = _starting(tmp_path, _spawn)
    await await_until(entered, what="the socket setup to start")
    assert threads != [threading.get_ident()], "the setup ran on the event loop"
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done(), "the start returned before its setup did"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _open_fds() == before and spawned == [] and stopped == []


@pytest.mark.asyncio
async def test_a_cancel_landing_as_the_daemon_spawns_closes_its_stdin_and_stops_it(
    tmp_path: Path, stopped: list[Any]
) -> None:
    daemon = object()

    async def _spawn(argv: list[str], **kw: Any) -> Any:
        asyncio.current_task().cancel()  # delivered at the start's next await
        return daemon

    before = _open_fds()
    with pytest.raises(asyncio.CancelledError):
        await _starting(tmp_path, _spawn)
    assert stopped == [daemon] and _open_fds() == before
