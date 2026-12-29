"""A Windows engine is asked to exit before its tree is terminated.

A KAS engine keeps a lease file per open session and deletes them only as it exits.
Terminated at once it leaves them behind, and a later start refuses the chat as "loaded
in another program" once Windows has given the dead engine's pid to another process.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _make_runtime

import kiro_crew.acp.runtime as rt_mod
from kiro_crew.acp import runtime_tree_kill
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.testing.wait import await_until


@pytest.fixture
def windows_kill(monkeypatch):
    """A live KAS runtime on Windows, and the order its teardown steps ran in."""
    rt, _, proc = _make_runtime()
    steps: list[str] = []
    proc.stdin.transport.is_closing.return_value = False
    proc.stdin.transport.abort.side_effect = lambda: steps.append("eof")

    async def _exits():
        steps.append("wait")
        proc.returncode = 0
        return 0

    async def _drain(process):
        assert process is proc
        steps.append("drain")
        process.returncode = 1 if process.returncode is None else process.returncode
        return True

    proc.wait = _exits
    pc = rt_mod.platform_compat
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(pc, "windows_tree_keeps_job", lambda pid: pid == proc.pid)
    monkeypatch.setattr(pc, "terminate_windows_asyncio_tree", _drain)
    monkeypatch.setattr(pc, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(pc, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt_mod, "authorize_runtime_kill", lambda *a, **k: True)
    monkeypatch.setattr(type(rt), "acp_backend", ACP_BACKEND_KAS)
    return rt, proc, steps


@pytest.mark.asyncio
async def test_a_deliberate_kill_lets_the_engine_exit_before_the_drain(windows_kill):
    rt, _, steps = windows_kill
    await rt.kill(expected=True, reason="graceful shutdown")
    assert steps == ["eof", "wait", "drain"]
    assert rt._process is None
    assert rt._process_tree_confirmed_dead is True


@pytest.mark.asyncio
async def test_an_engine_that_does_not_exit_is_still_drained(windows_kill, monkeypatch):
    rt, proc, steps = windows_kill
    monkeypatch.setattr(runtime_tree_kill, "_EOF_EXIT_GRACE_SECS", 0)
    proc.wait = asyncio.Event().wait
    await rt.kill(expected=True, reason="graceful shutdown")
    assert steps == ["eof", "drain"]
    assert rt._process is None


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["failure path", "no job", "other backend", "already exited"])
async def test_the_other_kills_drain_at_once(windows_kill, monkeypatch, case):
    """Only the job reaches a process whose parent exited, so a tree without one is not
    given the chance to lose its root."""
    rt, proc, steps = windows_kill
    if case == "no job":
        monkeypatch.setattr(rt_mod.platform_compat, "windows_tree_keeps_job", lambda pid: False)
    elif case == "other backend":
        monkeypatch.setattr(type(rt), "acp_backend", ACP_BACKEND_CLAUDE)
    elif case == "already exited":
        proc.returncode = 3
    await rt.kill(expected=case != "failure path", reason="graceful shutdown")
    assert steps == ["drain"]


@pytest.mark.asyncio
async def test_a_kill_cancelled_during_the_wait_drains_and_then_ends_cancelled(windows_kill):
    rt, proc, steps = windows_kill
    waiting = asyncio.Event()

    async def _never_exits():
        waiting.set()
        await asyncio.Event().wait()

    proc.wait = _never_exits
    task = asyncio.ensure_future(rt._kill_inner(expected=True, reason="graceful shutdown"))
    await await_until(waiting, what="the wait for the engine's exit")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the cancelled kill")
    assert steps == ["eof", "drain"]
    assert rt._process is None


@pytest.mark.asyncio
async def test_a_drain_that_fails_after_the_exit_keeps_the_process(windows_kill, monkeypatch):
    """The wait is a courtesy, never the proof that the tree is gone."""
    rt, proc, steps = windows_kill
    monkeypatch.setattr(
        rt_mod.platform_compat,
        "terminate_windows_asyncio_tree",
        AsyncMock(side_effect=OSError("still draining")),
    )
    with pytest.raises(OSError, match="still draining"):
        await rt.kill(expected=True, reason="graceful shutdown")
    assert steps == ["eof", "wait"]
    assert rt._process is proc
