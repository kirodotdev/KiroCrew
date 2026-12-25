"""An engine root's exit stops no scope, as on main.

``OOMPolicy=continue`` leaves a scope's tree running when its root dies, and the exit
itself stops nothing: the scope reaper's usual rules decide what follows. ``memory.events``
counts every kernel OOM kill over the scope's life, so a tool killed an hour ago
leaves ``oom_kill 1`` behind and says nothing about the death being handled now;
even a root the kernel did kill stops nothing on its exit. Preview on or off.
"""

from __future__ import annotations

import asyncio
import signal
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

_UNIT = "kirocrew-rt-00000000feedface.scope"
#: Read at import, before the Linux-only skip: Windows has no ``signal.SIGKILL``.
_SIGKILL = getattr(signal, "SIGKILL", 9)


@pytest.mark.skipif(sys.platform != "linux", reason="systemd scopes are Linux only")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fabric, returncode",
    [
        ("1", 1),  # an earlier tool's OOM kill, then the engine exits on its own
        ("1", -_SIGKILL),  # the kernel killed the root itself
        ("", -_SIGKILL),  # the same, the preview off
    ],
)
async def test_a_dead_roots_exit_stops_no_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fabric: str, returncode: int
) -> None:
    from kiro_crew import session_scope_reap

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    scope = tmp_path / _UNIT
    scope.mkdir()
    (scope / "memory.events").write_text(
        "low 0\nhigh 0\nmax 4\noom 1\noom_kill 1\noom_group_kill 0\n", encoding="utf-8"
    )
    stops: list[str] = []
    monkeypatch.setattr(session_scope_reap, "_instance_scope_dir", lambda: (tmp_path, ""))
    monkeypatch.setattr(
        session_scope_reap, "_systemctl_stop", lambda unit: stops.append(unit) or True
    )

    rt = AcpRuntime(work_dir=str(tmp_path))
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.pid = _UNALLOCATABLE_PID
    proc.returncode = returncode
    proc.wait = AsyncMock(return_value=returncode)
    rt._process, rt._pid, rt._initialized = proc, _UNALLOCATABLE_PID, True
    rt._scope_unit = _UNIT

    before = asyncio.all_tasks()
    threads_before = set(threading.enumerate())
    await rt._retire_tracking_after_exit()
    # Whatever the exit started on its own, in a task or a plain thread.
    started = asyncio.all_tasks() - before - {asyncio.current_task()}
    if started:
        await asyncio.wait(started, timeout=FALLBACK_TIMEOUT_SECS)
    # The loop's own worker threads live as long as the loop: what they were handed is
    # run to its end here, so only a thread the exit started itself is left to join.
    await finished(asyncio.get_running_loop().shutdown_default_executor(), "the loop's workers")
    for thread in set(threading.enumerate()) - threads_before:
        thread.join(FALLBACK_TIMEOUT_SECS)

    assert stops == []
