"""A stop or restart before the start has acted on its own records keeps what they owe.

The next start resumes the chats and the sub-agent runs a restart or an update cut. A
process that ends before it got to that step has resumed none of them, so its own record
must not replace theirs.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew import subagent_persistence as sp
from kiro_crew import subagent_restart_resume
from kiro_crew.dashboard import crew_api_approvals, interrupted_job_turns, restart_resume
from kiro_crew.subagent import SubagentManager
from kiro_crew.testing.wait import await_until, finished, until_parked


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(crew_api_approvals, "finish_writes_before_restart", AsyncMock())
    found = _make_state(tmp_path / "sessions")
    found.begin_slot_list_rebuild()
    return found


def _builds(monkeypatch, build: str) -> None:
    monkeypatch.setattr(restart_resume, "running_build", lambda: build)


def _running(state, name: str) -> None:
    state._slots[name] = SimpleNamespace(_turn_in_flight_generation=1, _run_started_at=1.0)


@pytest.fixture(autouse=True)
def _every_cut_chat_can_resume(_floor_monkeypatch):
    from kiro_crew.dashboard import chat_resume_all

    _floor_monkeypatch.setattr(chat_resume_all, "restart_can_resume", lambda _slot: True)
    _floor_monkeypatch.setattr(restart_resume, "removed_install_slots", lambda _state, _skip: [])
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda s: "k"
    )


@pytest.mark.asyncio
async def test_a_restart_in_the_window_keeps_the_restarts_record(state, monkeypatch):
    _builds(monkeypatch, "1")
    restart_resume.write_intent(["cut-before"])
    _running(state, "cut-now")
    await restart_resume.record_running_slots(state)
    assert restart_resume.take_intent_ordered() == ["cut-before", "cut-now"]


@pytest.mark.asyncio
async def test_a_stop_in_the_window_leaves_the_restarts_record_for_the_next_start(
    state, monkeypatch
):
    _builds(monkeypatch, "1")
    restart_resume.write_intent(["cut-before"])
    await restart_resume.record_running_slots(state, stop=True)
    assert restart_resume.take_intent_ordered() == ["cut-before"]


def _resumed_by_the_next_start() -> list[str]:
    """What the next start would resume, both records together, as it takes them."""
    taken = restart_resume.take_intent_ordered()
    return taken + [n for n in restart_resume.take_stop_cut_by_update_ordered() if n not in taken]


@pytest.mark.asyncio
async def test_a_stop_in_the_window_keeps_what_an_update_cut_owed(state, monkeypatch):
    """The next start runs the same new build. It resumes the update's chats, and not the one
    the person was in when the gateway was stopped: a stop and a start on one version resume
    nothing."""
    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(["cut-by-the-update"])
    _builds(monkeypatch, "new")
    _running(state, "cut-now")
    await restart_resume.record_running_slots(state, stop=True)
    # ``kirocrew resume`` still finds both.
    assert restart_resume.read_last_stop() == ["cut-now", "cut-by-the-update"]
    assert restart_resume.recorded_slot_names() == {"cut-by-the-update"}
    assert _resumed_by_the_next_start() == ["cut-by-the-update"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [True, False], ids=["stop", "restart"])
async def test_a_chat_whose_turn_a_wake_gives_again_is_resumed_by_no_record(
    state, monkeypatch, stop
):
    """The wake names its interrupted jobs, which the automatic resume does not: not the turn
    this end cuts, nor the one the record this start still had to act on leaves to it."""
    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(
        ["wake-owed", "cut-by-the-update"], woken=frozenset({"wake-owed"})
    )
    _builds(monkeypatch, "new")
    _running(state, "wake-cut-now")
    monkeypatch.setattr(
        interrupted_job_turns,
        "saved_cut_wakes",
        AsyncMock(return_value=frozenset({"wake-cut-now"})),
    )
    await restart_resume.record_running_slots(state, stop=stop)
    if stop:
        assert restart_resume.read_last_stop() == ["wake-cut-now", "wake-owed", "cut-by-the-update"]
        _builds(monkeypatch, "newer")
    assert _resumed_by_the_next_start() == ["cut-by-the-update"]


@pytest.mark.asyncio
async def test_a_chat_the_person_went_on_with_is_judged_by_the_stop_that_cuts_it(
    state, monkeypatch
):
    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(["taken-over", "cut-by-the-update"])
    _builds(monkeypatch, "new")
    _running(state, "taken-over")
    await restart_resume.record_running_slots(state, stop=True)
    assert _resumed_by_the_next_start() == ["cut-by-the-update"]


def _cut_earlier(record: Path) -> float:
    """Make *record* 20 minutes old, and return its time."""
    cut_at = record.stat().st_mtime - 1200
    os.utime(record, (cut_at, cut_at))
    return cut_at


def _the_time(stamp: float) -> object:
    """*stamp* to two seconds. By default ``approx`` takes half an hour off for the same time."""
    return pytest.approx(stamp, abs=2)


@pytest.mark.asyncio
async def test_what_is_carried_over_is_as_old_as_its_cut(state, monkeypatch):
    """The bound of 30 minutes counts from the cut, however often a start is stopped."""
    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(["cut-by-the-update"])
    cut_at = _cut_earlier(restart_resume.last_stop_path())
    restart_resume.write_intent(["cut-by-the-restart"])
    _builds(monkeypatch, "new")
    await restart_resume.record_running_slots(state, stop=True)
    assert restart_resume.intent_path().stat().st_mtime == _the_time(cut_at)
    assert _resumed_by_the_next_start() == ["cut-by-the-restart", "cut-by-the-update"]


async def _held(state, monkeypatch) -> asyncio.Task:
    """The start has taken its records and waits for the boot's MCP apply."""
    from kiro_crew.mcp_gateway import live_manager

    waiting = asyncio.Event()

    async def _apply(_what) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(live_manager, "wait_for_boot_apply", _apply)
    task = asyncio.create_task(restart_resume.resume_after_restart(state))
    await await_until(waiting, what="the resume that waits")
    return task


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [True, False], ids=["stop", "restart"])
@pytest.mark.parametrize("cut_by", ["update", "restart"])
async def test_an_end_while_the_resume_waits_leaves_each_chat_to_the_next_start(
    state, monkeypatch, cut_by, stop
):
    _builds(monkeypatch, "old")
    write = restart_resume.write_last_stop if cut_by == "update" else restart_resume.write_intent
    write(["cut-first", "cut-second"])
    _builds(monkeypatch, "new")
    task = await _held(state, monkeypatch)
    try:
        assert not restart_resume.recorded_slot_names(), "this start took them"
        await restart_resume.record_running_slots(state, stop=stop)
    finally:
        task.cancel()
        await finished(asyncio.wait({task}), "the end of the resume")
    assert restart_resume.recorded_slot_names() == {"cut-first", "cut-second"}
    assert _resumed_by_the_next_start() == ["cut-first", "cut-second"]
    # Once: the start after that one finds nothing.
    assert _resumed_by_the_next_start() == []


@pytest.mark.asyncio
async def test_a_stop_while_the_resume_waits_resumes_no_chat_it_cuts_itself(state, monkeypatch):
    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(["cut-by-the-update"])
    _builds(monkeypatch, "new")
    task = await _held(state, monkeypatch)
    try:
        _running(state, "cut-now")
        await restart_resume.record_running_slots(state, stop=True)
    finally:
        task.cancel()
        await finished(asyncio.wait({task}), "the end of the resume")
    assert _resumed_by_the_next_start() == ["cut-by-the-update"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [True, False], ids=["stop", "restart"])
async def test_an_end_before_there_is_a_dashboard_leaves_every_record(state, monkeypatch, stop):
    """The start was cut before its server existed. It has shown and resumed no chat."""
    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(["cut-by-the-update"])
    restart_resume.write_intent(["cut-by-the-restart"])
    subagent_restart_resume.write_record(["run"], stop=False, build="old")
    _builds(monkeypatch, "new")
    await restart_resume.record_running_slots(None, stop=stop)
    assert _resumed_by_the_next_start() == ["cut-by-the-restart", "cut-by-the-update"]
    assert subagent_restart_resume.take_record("new") == frozenset({"run"})


@pytest.mark.asyncio
async def test_a_stop_on_the_same_build_still_resumes_nothing_by_itself(state, monkeypatch):
    _builds(monkeypatch, "same")
    restart_resume.write_last_stop(["ended-on-purpose"])
    _running(state, "cut-now")
    await restart_resume.record_running_slots(state, stop=True)
    assert restart_resume.read_last_stop() == ["cut-now"]
    assert restart_resume.take_stop_cut_by_update_ordered() == []


@pytest.mark.asyncio
async def test_a_stop_after_the_resume_step_writes_its_own_record(state, monkeypatch):
    from kiro_crew.dashboard import chat_resume_all

    _builds(monkeypatch, "old")
    restart_resume.write_last_stop(["cut-by-the-update"])
    _builds(monkeypatch, "new")
    monkeypatch.setattr(chat_resume_all, "start_resume_all", lambda *_a, **_k: (202, {"total": 1}))
    await restart_resume.resume_after_restart(state)
    _running(state, "cut-now")
    await restart_resume.record_running_slots(state, stop=True)
    assert restart_resume.read_last_stop() == ["cut-now"]
    assert restart_resume.take_stop_cut_by_update_ordered() == []


# ── The sub-agent runs ──


@pytest.fixture
def _workspace(tmp_path, monkeypatch, close_subagent_managers):
    (tmp_path / "workspace").mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "workspace"))


@pytest.mark.asyncio
@pytest.mark.usefixtures("_workspace")
async def test_a_stop_while_the_notices_wait_leaves_the_sub_agent_record(monkeypatch):
    sp.create_agent_folder("orp0301", task="read the logs", parent_session="dashboard:chat-7")
    subagent_restart_resume.write_record(["orp0301"], stop=False, build="1")
    manager = SubagentManager(
        sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock(), hold_orphan_notices=True
    )
    monkeypatch.setattr(manager, "_is_pid_alive", lambda _pid: False)
    sweep = asyncio.create_task(manager._reconcile_orphans())
    await until_parked(manager._orphan_notice_gate)
    assert subagent_restart_resume.record_path().exists()
    sweep.cancel()
    await finished(asyncio.wait({sweep}), "the end of the sweep")
    assert subagent_restart_resume.take_record("1") == frozenset({"orp0301"})


@pytest.mark.asyncio
@pytest.mark.usefixtures("_workspace")
async def test_with_no_orphan_the_sub_agent_record_is_taken_at_once():
    subagent_restart_resume.write_record(["finished"], stop=False, build="1")
    manager = SubagentManager(
        sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock(), hold_orphan_notices=True
    )
    await await_until(asyncio.create_task(manager._reconcile_orphans()), what="the sweep")
    assert not subagent_restart_resume.record_path().exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop, next_build, resumed",
    [
        # A stop and a start on one version resume nothing the stop itself cut.
        (True, "1", {"cut-before"}),
        (True, "2", {"cut-before", "cut-now"}),
        (False, "1", {"cut-before", "cut-now"}),
    ],
)
async def test_a_run_cut_in_the_window_is_judged_by_its_own_cut(
    state, monkeypatch, stop, next_build, resumed
):
    _builds(monkeypatch, "1")
    subagent_restart_resume.write_record(["cut-before"], stop=False, build="1")
    monkeypatch.setattr(subagent_restart_resume, "running_ids", lambda *_a: ["cut-now"])
    await restart_resume.record_running_slots(state, stop=stop)
    assert subagent_restart_resume.take_record(next_build) == frozenset(resumed)
    # Taken once, wherever each of them was written.
    assert subagent_restart_resume.take_record(next_build) == frozenset()


@pytest.mark.asyncio
async def test_two_stops_in_two_windows_carry_a_run_over_twice(state, monkeypatch):
    _builds(monkeypatch, "1")
    subagent_restart_resume.write_record(["first"], stop=False, build="1")
    cut_at = _cut_earlier(subagent_restart_resume.record_path())
    monkeypatch.setattr(subagent_restart_resume, "running_ids", lambda *_a: ["second"])
    await restart_resume.record_running_slots(state, stop=True)
    _builds(monkeypatch, "2")
    monkeypatch.setattr(subagent_restart_resume, "running_ids", lambda *_a: ["third"])
    await restart_resume.record_running_slots(state, stop=True)
    assert subagent_restart_resume.carried_path().stat().st_mtime == _the_time(cut_at)
    assert subagent_restart_resume.take_record("2") == frozenset({"first", "second"})


@pytest.mark.asyncio
async def test_a_run_cut_after_the_sweep_is_recorded_as_the_stop_cuts_it(state, monkeypatch):
    _builds(monkeypatch, "1")
    subagent_restart_resume.write_record(["left-over"], stop=False, build="1")
    monkeypatch.setattr(subagent_restart_resume, "running_ids", lambda *_a: ["cut-now"])
    state.startup_tabs_rebuilt.set()
    await restart_resume.record_running_slots(state, stop=True)
    assert subagent_restart_resume.take_record("1") == frozenset()
