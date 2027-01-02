"""The spawning gateway hands the daemon its own start token (``--owner-start``).

A daemon that reads its owner's start time itself can read it after the owner
exited and the kernel gave its pid number to another process. It would then take
that process's token as the owner's, and the owner check and the owner-liveness
watch would both accept it. So the owner reads its own token before the spawn,
and the daemon compares against that one.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import manager as mgr
from kiro_crew.testing.wait import await_until, finished

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="unix sockets")


def _flag_values(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == flag]


async def _spawn_argv(monkeypatch: pytest.MonkeyPatch, sock_dir: Path) -> list[str]:
    launched: list[list[str]] = []

    async def launch(*argv: str, **_kwargs: Any) -> SimpleNamespace:
        launched.append(list(argv))
        return SimpleNamespace(returncode=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    m = mgr.GatewayManager(mgr.GatewaySpec(socket_path=sock_dir / "gw.sock"))
    monkeypatch.setattr(m, "_gatewayd_log_path", lambda: sock_dir / "logs" / "mcp-gatewayd.stdout")
    monkeypatch.setattr(m, "_host_memory_mb", lambda: 2048.0)
    monkeypatch.setattr(m, "_credential_watch_paths", lambda: [])
    await m._spawn_once()
    return launched[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("token", "flag"), [("own-token", ["own-token"]), (None, [])])
async def test_the_manager_hands_the_daemon_its_own_start_token(
    monkeypatch: pytest.MonkeyPatch, short_sock_dir: Path, token: Any, flag: list[str]
) -> None:
    me = os.getpid()
    monkeypatch.setattr(
        platform_compat, "get_process_start_id", lambda pid: token if pid == me else "other"
    )
    argv = await _spawn_argv(monkeypatch, short_sock_dir)
    assert _flag_values(argv, "--owner-pid") == [str(me)]
    assert _flag_values(argv, "--owner-start") == flag


def test_the_daemon_reads_the_owner_start_flag() -> None:
    args = gw._build_argparser().parse_args(["--owner-pid", "7", "--owner-start", "tok en"])
    assert args.owner_start == "tok en"
    assert gw._build_argparser().parse_args(["--owner-pid", "7"]).owner_start == ""


async def _boot(
    short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch, owner_start: str
) -> tuple[tuple[Any, ...], list[int], Any]:
    """Boot an owned daemon whose owner pid now reads ``recycled``.

    Returns the args the owner watch was armed with, the pids whose start time
    was read, and the baseline the owner check compares against.
    """
    owner = os.getppid()
    reads: list[int] = []
    real_start_time = gw._get_process_start_id

    def _start_time(pid: int) -> Any:
        if pid == owner:
            reads.append(pid)
            return "recycled"
        return real_start_time(pid)

    armed: asyncio.Future[tuple[Any, ...]] = asyncio.get_running_loop().create_future()
    baseline: list[Any] = []

    async def _watch(*args: Any) -> None:
        baseline.append(gw._OWNER_START_TIME)
        armed.set_result(args)
        await args[-1].wait()

    # ``run_gatewayd`` publishes these for the life of the process; put them back.
    monkeypatch.setattr(gw, "_OWNER_PID", gw._OWNER_PID)
    monkeypatch.setattr(gw, "_OWNER_START_TIME", gw._OWNER_START_TIME)
    monkeypatch.setattr(gw, "_OWN_START_TIME", gw._OWN_START_TIME)
    monkeypatch.setattr(gw, "_get_process_start_id", _start_time)
    monkeypatch.setattr(gw, "_owner_liveness_sweeper", _watch)
    stop = asyncio.Event()
    run = asyncio.create_task(
        gw.run_gatewayd(
            short_sock_dir / "owner.sock",
            max_backends=1,
            idle_timeout_secs=60,  # flake-ok: backend eviction age, not a wait
            stop_event=stop,
            owner_pid=owner,
            owner_start=owner_start,
        )
    )
    try:
        args = await await_until(armed, what="the owner watch to arm")
        stop.set()
        await finished(run, "run_gatewayd to drain")
    finally:
        stop.set()
        if not run.done():
            run.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await run
    return args, reads, baseline[0]


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_pid_recycled_before_the_daemon_starts_is_not_its_owner(
    short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, reads, baseline = await _boot(short_sock_dir, monkeypatch, "owner-token")
    assert baseline == "owner-token"
    assert args[1] == "owner-token"
    assert reads == []


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_without_the_flag_the_daemon_reads_the_owner_itself(
    short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, reads, baseline = await _boot(short_sock_dir, monkeypatch, "")
    assert baseline == "recycled"
    assert args[1] == "recycled"
    assert reads == [os.getppid()]
