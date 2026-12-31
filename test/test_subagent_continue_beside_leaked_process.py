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

from kiro_crew import platform_compat
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import continuation
from kiro_crew.subagent_manager.pid_record import pid_incarnation
from kiro_crew.subagent_persistence import (
    _agent_dir,
    create_agent_folder,
    read_tombstone,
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
@pytest.mark.skipif(not _LINUX_PROC, reason="the identity check reads /proc")
@pytest.mark.parametrize("boot_now", ["boot-a", None], ids=["readable", "boot-id-hidden"])
async def test_a_wall_clock_step_forward_does_not_free_the_conversation(
    live_proc, monkeypatch, boot_now
) -> None:
    # An hour's step after the record leaves its wall-clock stamp an hour behind.
    monkeypatch.setattr(platform_compat, "_linux_boot_id", lambda: "boot-a")
    await asyncio.to_thread(
        _leaked_run,
        "leaked-j",
        live_proc.pid,
        pid_recorded_at=time.time() - 3600,
        pid_incarnation=platform_compat.process_incarnation_id(live_proc.pid),
    )
    monkeypatch.setattr(platform_compat, "_linux_boot_id", lambda: boot_now)
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-j")
    assert _refused(info, "leaked-j"), info and info.error
    spawn.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.skipif(not _LINUX_PROC, reason="the identity check reads /proc")
@pytest.mark.parametrize("boot_now", ["boot-a", None], ids=["readable", "boot-id-hidden"])
async def test_a_wall_clock_step_back_does_not_hold_for_a_reused_pid(
    live_proc, monkeypatch, boot_now
) -> None:
    monkeypatch.setattr(platform_compat, "_linux_boot_id", lambda: boot_now)
    await asyncio.to_thread(
        _leaked_run,
        "leaked-k",
        live_proc.pid,
        pid_recorded_at=time.time() + 3600,
        pid_incarnation="1:an-earlier-process",
    )
    info, spawn = await _continue(_manager(_mock_sessions(resumed=True)), "leaked-k")
    assert info is spawn.return_value
    spawn.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["PermissionError", None], ids=["kill-failed", "killed"])
async def test_an_orphans_failed_kill_holds_while_its_notice_is_pending(
    live_proc, monkeypatch, error
) -> None:
    await asyncio.to_thread(create_agent_folder, "orphan-m", memory_mode="persistent")
    await asyncio.to_thread(
        update_state, "orphan-m", pid=live_proc.pid, session_id="s", provider="acp"
    )
    manager = _manager(_mock_sessions(resumed=True))
    monkeypatch.setattr(manager, "_is_orphan_process", lambda _pid, _at: True)
    monkeypatch.setattr(manager, "_kill_orphan_pid", AsyncMock(return_value=error))
    seen = []

    async def notice(agent_id, _state, _has_result):
        assert read_tombstone(agent_id) is None
        if error:  # The hold needs no second read of the record, here or below.
            (_agent_dir(agent_id) / "state.json").write_text("{not json", encoding="utf-8")
        info, spawn = await _continue(manager, agent_id)
        seen.append((_refused(info, agent_id), spawn.await_count))

    monkeypatch.setattr(manager, "_notify_orphan", notice)
    manager._orphan_notice_gate = asyncio.Event()
    manager.start_reaper()
    # Asked for before the sweep has judged the orphan: it waits for the answer.
    early, spawn = await asyncio.wait_for(_continue(manager, "orphan-m"), timeout=30)
    assert (_refused(early, "orphan-m"), spawn.await_count) == ((True, 0) if error else (False, 1))
    manager.release_orphan_notices()
    await asyncio.wait_for(manager._reconcile_task, timeout=30)
    assert seen == [(True, 0) if error else (False, 1)]
    assert (read_tombstone("orphan-m") or {}).get("leaked_process", False) is bool(error)
    info, _spawn = await _continue(manager, "orphan-m")
    assert _refused(info, "orphan-m") is bool(error)
    assert list(manager._held_orphans) == (["orphan-m"] if error else [])
    monkeypatch.setattr(manager, "_is_pid_alive", lambda _pid: False)
    await _continue(manager, "orphan-m")
    assert manager._held_orphans == {}


@pytest.mark.asyncio
async def test_a_stalled_sweep_refuses_a_continuation_instead_of_keeping_it(monkeypatch) -> None:
    monkeypatch.setattr(continuation, "_ORPHANS_JUDGED_WAIT_SECS", 0)
    manager = _manager(_mock_sessions(resumed=True))
    manager._orphans_judged.clear()
    info, spawn = await asyncio.wait_for(_continue(manager, "any-run"), timeout=30)
    assert info is not None and info.error.startswith("conversation_busy: the restart cleanup")
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_sweep_that_fails_part_way_holds_every_orphan_it_did_not_judge(
    live_proc, monkeypatch
) -> None:
    runs = ("orphan-1", "orphan-2", "orphan-3")
    for run in runs:
        await asyncio.to_thread(create_agent_folder, run, memory_mode="persistent")
        await asyncio.to_thread(update_state, run, pid=live_proc.pid)
    manager = _manager(_mock_sessions(resumed=True))
    monkeypatch.setattr(manager, "_is_orphan_process", lambda _pid, _at: True)
    # The first orphan's check fails, and the sweep ends at the second.
    end = AsyncMock(side_effect=[RuntimeError("boom"), asyncio.CancelledError()])
    monkeypatch.setattr(manager, "_end_orphan_process", end)
    manager.start_reaper()
    for run in runs:
        info, spawn = await asyncio.wait_for(_continue(manager, run), timeout=30)
        assert _refused(info, run), info and info.error
        spawn.assert_not_awaited()
    assert end.await_count == 2


@pytest.mark.asyncio
@pytest.mark.skipif(not _LINUX_PROC, reason="the identity check reads /proc")
@pytest.mark.parametrize("now", ["own", "reused-pid", "exited"])
async def test_a_record_made_without_the_boot_id_holds_only_for_its_running_process(
    live_proc, monkeypatch, now
) -> None:
    monkeypatch.setattr(platform_compat, "_linux_boot_id", lambda: None)
    identity = pid_incarnation(live_proc.pid)
    assert identity == f"{platform_compat.process_start_time(live_proc.pid)}:"
    record = {"pid_recorded_at": time.time(), "pid_incarnation": identity}
    await asyncio.to_thread(_leaked_run, "leaked-p", live_proc.pid, **record)
    if now == "reused-pid":
        monkeypatch.setattr(platform_compat, "process_start_time", lambda _pid: "1")
    # An exited process keeps its pid and start ticks until it is reaped.
    monkeypatch.setattr(platform_compat, "pid_is_zombie", lambda _pid: now == "exited")
    manager = _manager(_mock_sessions(resumed=True))
    info, _spawn = await _continue(manager, "leaked-p")
    assert _refused(info, "leaked-p") is (now == "own")
    # The sweep keeps the mark only for the same answer.
    await manager._reconcile_orphans()
    assert (read_tombstone("leaked-p") or {}).get("leaked_process", False) is (now == "own")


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
