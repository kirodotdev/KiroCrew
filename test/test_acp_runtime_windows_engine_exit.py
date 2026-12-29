"""A Windows engine is asked to exit before its tree is terminated.

A KAS engine keeps a lease file per open session and deletes them only as it exits.
Terminated at once it leaves them behind, and a later start refuses the chat as "loaded
in another program" once Windows has given the dead engine's pid to another process.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _make_runtime

import kiro_crew.acp.runtime as rt_mod
from kiro_crew.acp import runtime_tree_kill
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import _CLOSE_ALL_CONCURRENCY, SessionManager, _Session
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until


def _live_engine(steps, *, exits=True):
    """A live KAS runtime that exits on stdin's EOF, recording the order of its teardown.

    ``wait()`` never returns: a descendant still holds the engine's stdout, so asyncio
    knows the return code and wakes no waiter.
    """
    rt, _, proc = _make_runtime()
    proc.stdin.transport.is_closing.return_value = False

    def _eof():
        steps.append("eof")
        if exits:
            proc.returncode = 0

    proc.stdin.transport.abort.side_effect = _eof
    proc.wait = asyncio.Event().wait
    return rt, proc


@pytest.fixture
def windows_kill(monkeypatch):
    """A live runtime on Windows, and the order its teardown steps ran in."""
    steps: list[str] = []
    rt, proc = _live_engine(steps)

    async def _drain(process):
        steps.append("drain" if process.returncode is None else "drain after exit")
        process.returncode = 1 if process.returncode is None else process.returncode
        return True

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
async def test_a_deliberate_kill_lets_the_engine_exit_before_the_drain(windows_kill, caplog):
    rt, _, steps = windows_kill
    with caplog.at_level("INFO", logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True, reason="graceful shutdown")
    assert steps == ["eof", "drain after exit"]
    assert rt._process is None
    assert rt._process_tree_confirmed_dead is True
    assert "still ran" not in caplog.text


@pytest.mark.asyncio
async def test_an_engine_that_does_not_exit_is_still_drained(windows_kill, monkeypatch, caplog):
    rt, proc, steps = windows_kill
    monkeypatch.setattr(runtime_tree_kill, "_EOF_EXIT_GRACE_SECS", 0)
    proc.stdin.transport.abort.side_effect = lambda: steps.append("eof")
    with caplog.at_level("INFO", logger="kiro_crew.acp.runtime"):
        await rt.kill(expected=True, reason="graceful shutdown")
    assert steps == ["eof", "drain"]
    assert rt._process is None
    assert "still ran" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["not expected", "no job", "other backend", "already exited"])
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
    await rt.kill(expected=case != "not expected", reason="graceful shutdown")
    assert steps == ["drain after exit" if case == "already exited" else "drain"]


@pytest.mark.asyncio
async def test_a_kill_cancelled_during_the_wait_drains_and_then_ends_cancelled(
    windows_kill, monkeypatch
):
    rt, proc, steps = windows_kill
    monkeypatch.setattr(runtime_tree_kill, "_EOF_EXIT_GRACE_SECS", FALLBACK_TIMEOUT_SECS)
    asked = asyncio.Event()

    def _eof():
        steps.append("eof")
        asked.set()

    proc.stdin.transport.abort.side_effect = _eof
    task = asyncio.ensure_future(rt._kill_inner(expected=True, reason="graceful shutdown"))
    await await_until(asked, what="the engine being asked to exit")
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
    assert steps == ["eof"]
    assert rt._process is proc


@pytest.mark.asyncio
async def test_a_gateway_stop_asks_every_engine_before_any_wait_ends(windows_kill, monkeypatch):
    """More sessions than shutdown slots: a wait must not keep the later engines from
    being asked inside the stop's one deadline, while the drains stay bounded."""
    _, _, steps = windows_kill
    pc = rt_mod.platform_compat
    monkeypatch.setattr(pc, "windows_tree_keeps_job", lambda pid: True)
    monkeypatch.setattr(runtime_tree_kill, "_EOF_EXIT_GRACE_SECS", FALLBACK_TIMEOUT_SECS)
    count = _CLOSE_ALL_CONCURRENCY * 2 + 1
    engines = [_live_engine(steps, exits=False) for _ in range(count)]
    asked: list[object] = []
    draining = {"now": 0, "most": 0}

    def _ask(proc):
        asked.append(proc)
        if len(asked) == count:  # Not one engine exits before the last was asked.
            for _, each in engines:
                each.returncode = 0

    async def _drain(process):
        draining["now"] += 1
        draining["most"] = max(draining["most"], draining["now"])
        for _ in range(5):
            await asyncio.sleep(0)
        draining["now"] -= 1
        return True

    monkeypatch.setattr(pc, "terminate_windows_asyncio_tree", _drain)
    manager = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    for index, (rt, proc) in enumerate(engines):
        proc.stdin.transport.abort.side_effect = lambda proc=proc: _ask(proc)
        provider = MagicMock()
        provider.shutdown = lambda rt=rt: rt.kill(expected=True, reason="provider shutdown")
        manager._sessions[f"chat-{index}"] = _Session(provider=provider)
    await manager.close_all()
    assert len(asked) == count
    assert all(rt._process is None for rt, _ in engines)
    assert 1 < draining["most"] <= _CLOSE_ALL_CONCURRENCY
