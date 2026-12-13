"""A continuation after a gateway restart is refused while a prior run's leaked process lives.

A kill that could not end a run's process marks its tombstone ``leaked_process``.
The in-memory hold (``SubagentInfo._kill_unconfirmed``) that refuses a
continuation is lost on a restart, so a fresh manager reads the mark from disk:
the conversation stays held while the recorded process runs, and is free once it
is gone or the pid has been reused by a process started after the record.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from subagent_continuable_helpers import _manager, _mock_sessions
from subagent_persistence_helpers import proc_inode_built_late

from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import continuation
from kiro_crew.subagent_persistence import (
    _agent_dir,
    create_agent_folder,
    update_state,
    write_tombstone,
)

pytestmark = [
    pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory"),
    # Every case shares the one interpreter child below, so they run on one worker.
    pytest.mark.xdist_group("leaked_process_child"),
]

_LINUX_PROC = Path("/proc/self").is_dir()


@pytest.fixture(scope="module")
def live_proc():
    """One process this module starts and ends, standing in for the leaked runtime.

    No case ends it: the case about a process that is gone answers liveness itself.
    """
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        yield child
    finally:
        child.kill()
        child.wait(timeout=30)


def _leaked_run(agent_id: str, pid: int, *, pid_recorded_at: float, **state: object) -> None:
    """Leave *agent_id* on disk the way a prior gateway run's failed kill leaves it."""
    create_agent_folder(agent_id, memory_mode="persistent")
    update_state(
        agent_id,
        pid=pid,
        pid_recorded_at=pid_recorded_at,
        session_id=f"sid-{agent_id}",
        provider="acp",
        keep=True,
        **state,
    )
    write_tombstone(agent_id, cause="cancelled", recovery_action="none", leaked_process=True)


async def _continue(
    manager: SubagentManager, conv_id: str
) -> tuple[SubagentInfo | None, AsyncMock]:
    """Continue *conv_id*; the spawn itself is a double, since only the gate is under test."""
    started = SubagentInfo(id="follow-up", task="follow up")
    with (
        patch.object(manager, "spawn_async", new=AsyncMock(return_value=started)) as spawn,
        patch.object(manager, "_promote_conversation", return_value=object()),
    ):
        info = await manager.continue_conversation_async(conv_id, "follow up")
    return info, spawn


def _refused(info: SubagentInfo | None, run_id: str) -> bool:
    return (
        info is not None
        and info.error.startswith("conversation_busy")
        and f"run {run_id}'s process was not confirmed stopped" in info.error
    )


@pytest.mark.asyncio
async def test_a_fresh_manager_refuses_a_continuation_beside_the_leaked_process(live_proc) -> None:
    await asyncio.to_thread(_leaked_run, "leaked-a", live_proc.pid, pid_recorded_at=time.time())
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-a")
    assert _refused(info, "leaked-a"), info and info.error
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_conversation_is_free_once_the_leaked_process_is_gone(live_proc) -> None:
    await asyncio.to_thread(_leaked_run, "leaked-b", live_proc.pid, pid_recorded_at=time.time())
    manager = _manager(_mock_sessions(resumed=True))
    refused, _ = await _continue(manager, "leaked-b")
    assert _refused(refused, "leaked-b"), refused and refused.error
    with patch.object(manager, "_is_pid_alive", return_value=False) as alive:
        info, spawn = await _continue(manager, "leaked-b")
    alive.assert_called_with(live_proc.pid)
    assert info is spawn.return_value
    spawn.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.skipif(not _LINUX_PROC, reason="the start-time check reads /proc")
async def test_a_pid_reused_by_a_later_process_does_not_hold_the_conversation(live_proc) -> None:
    # The record predates the live process's start, so the pid names another process.
    await asyncio.to_thread(
        _leaked_run, "leaked-c", live_proc.pid, pid_recorded_at=time.time() - 3600
    )
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-c")
    assert info is spawn.return_value
    spawn.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.skipif(not _LINUX_PROC, reason="the start-time check reads /proc")
async def test_a_proc_entry_first_looked_up_late_still_holds_the_conversation(live_proc) -> None:
    # The process started before its record; only its /proc inode is newer.
    await asyncio.to_thread(_leaked_run, "leaked-i", live_proc.pid, pid_recorded_at=time.time())
    with proc_inode_built_late(live_proc.pid):
        info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-i")
    assert _refused(info, "leaked-i"), info and info.error
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_leaked_continuation_run_holds_the_conversation_it_ran_on(live_proc) -> None:
    # The leaked process belongs to a follow-up run of the conversation, not to its first run.
    await asyncio.to_thread(create_agent_folder, "owner-d", memory_mode="persistent")
    await asyncio.to_thread(
        update_state, "owner-d", session_id="sid-owner-d", provider="acp", keep=True
    )
    await asyncio.to_thread(write_tombstone, "owner-d", cause="delivered", recovery_action="none")
    await asyncio.to_thread(
        _leaked_run,
        "followup-d",
        live_proc.pid,
        pid_recorded_at=time.time(),
        conversation_key="subagent:owner-d",
    )
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "owner-d")
    assert _refused(info, "followup-d"), info and info.error
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_mark_on_another_conversation_does_not_hold_this_one(live_proc) -> None:
    await asyncio.to_thread(_leaked_run, "leaked-e", live_proc.pid, pid_recorded_at=time.time())
    await asyncio.to_thread(create_agent_folder, "other-e", memory_mode="persistent")
    await asyncio.to_thread(
        update_state, "other-e", session_id="sid-other-e", provider="acp", keep=True
    )
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "other-e")
    assert info is spawn.return_value
    spawn.assert_awaited_once()


@pytest.mark.asyncio
async def test_without_proc_a_live_recorded_pid_holds_the_conversation(
    live_proc, tmp_path, monkeypatch
) -> None:
    # No start time to compare, so even a record older than the process cannot free it.
    monkeypatch.setattr(continuation, "_PROC_ROOT", tmp_path / "no-proc")
    await asyncio.to_thread(
        _leaked_run, "leaked-g", live_proc.pid, pid_recorded_at=time.time() - 3600
    )
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-g")
    assert _refused(info, "leaked-g"), info and info.error
    spawn.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.skipif(not _LINUX_PROC, reason="the start-time check reads /proc")
async def test_a_record_with_no_usable_time_does_not_hold_the_conversation(live_proc) -> None:
    await asyncio.to_thread(_leaked_run, "leaked-h", live_proc.pid, pid_recorded_at="soon")
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-h")
    assert info is spawn.return_value
    spawn.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("record", ["no pid", "corrupt tombstone"])
async def test_a_mark_that_names_no_readable_process_does_not_hold_the_conversation(
    live_proc, record: str
) -> None:
    """Fails open, as the startup sweep and the pruner read the same record.

    With no pid there is no process to wait for; an unreadable tombstone carries
    no readable mark, and the pid in ``state.json`` alone can be a shared runtime
    the run never owned, so holding on it could hold the conversation for that
    runtime's whole life.
    """
    if record == "no pid":
        await asyncio.to_thread(create_agent_folder, "leaked-f", memory_mode="persistent")
        await asyncio.to_thread(
            update_state, "leaked-f", session_id="sid-leaked-f", provider="acp", keep=True
        )
        await asyncio.to_thread(
            write_tombstone,
            "leaked-f",
            cause="cancelled",
            recovery_action="none",
            leaked_process=True,
        )
    else:
        await asyncio.to_thread(_leaked_run, "leaked-f", live_proc.pid, pid_recorded_at=time.time())
        (_agent_dir("leaked-f") / "tombstone.json").write_text("{not json", encoding="utf-8")
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-f")
    assert info is spawn.return_value
    spawn.assert_awaited_once()
