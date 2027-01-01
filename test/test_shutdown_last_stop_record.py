"""What the gateway's graceful shutdown records for ``kirocrew resume``, and that a boot on the same version replays none of it."""

from __future__ import annotations

import logging
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_helpers import _mock_context_builder  # noqa: F401
from slack_gateway_helpers import _restore_update_check_cache  # noqa: F401
from slack_gateway_helpers import _make_orchestrator, _mock_dashboard_state, _mock_sessions
from test_gateway_exit_path import seams  # noqa: F401
from test_gateway_exit_path import _bare_orchestrator, _graceful_exit_seams

from kiro_crew.config.sections_agent import AgentConfig


@pytest.mark.asyncio
async def test_shutdown_records_the_chats_it_cuts_before_memory_or_sessions_stop(monkeypatch):
    """A stop records the chats it cuts for ``kirocrew resume`` before anything can end them."""
    from kiro_crew.dashboard import restart_resume

    order: list[str] = []
    monkeypatch.setattr(
        restart_resume, "write_intent", lambda names: order.append(f"boot record {names}")
    )
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {
        "cut": SimpleNamespace(_turn_in_flight_generation=2),
        "idle": SimpleNamespace(_turn_in_flight_generation=0),
    }
    orch._memory_startup = MagicMock()
    orch._memory_startup.stop.side_effect = lambda: order.append("memory-stop")
    orch.sessions = _mock_sessions()
    orch.sessions.close_all = AsyncMock(side_effect=lambda *_a, **_k: order.append("close"))
    monkeypatch.setattr(
        restart_resume, "write_last_stop", lambda names, **_kw: order.append(f"record {names}")
    )

    await orch._shutdown()

    assert order[0] == "record ['cut']", order
    assert {"memory-stop", "close"} <= set(order), order
    assert not [step for step in order if step.startswith("boot record")], order


@pytest.mark.asyncio
async def test_a_stop_before_the_desktop_relaunch_records_a_planned_restart(monkeypatch):
    """The desktop app's stop before its own relaunch resumes the chats it cuts on any build."""
    from kiro_crew.dashboard import crew_api_approvals, restart_resume

    order: list[str] = []
    monkeypatch.setattr(
        restart_resume, "write_intent", lambda names: order.append(f"boot record {names}")
    )
    monkeypatch.setattr(
        restart_resume, "write_last_stop", lambda names, **_kw: order.append(f"record {names}")
    )
    monkeypatch.setattr(crew_api_approvals, "finish_writes_before_restart", AsyncMock())
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"cut": SimpleNamespace(_turn_in_flight_generation=2)}
    orch.dashboard_state._shutdown_is_restart = True
    orch.sessions = _mock_sessions()

    await orch._shutdown()

    assert "boot record ['cut']" in order, order
    assert not [step for step in order if step.startswith("record ")], order


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("restart", "overnight", "kept"),
    [(True, True, True), (True, False, False), (False, False, False)],
    ids=["overnight-relaunch", "desktop-relaunch", "quit"],
)
async def test_only_the_desktops_overnight_relaunch_copies_the_yeses_before_sessions_close(
    monkeypatch, restart, overnight, kept
):
    """The desktop app's overnight relaunch keeps the session yeses, as the in-place
    overnight restart does; its other relaunches and Quit keep none."""
    from kiro_crew.dashboard import crew_api_approvals, kept_session_yeses, restart_resume

    order: list[str] = []
    copied = {"at": 0, "chats": {"cut": {"session": "s", "kinds": ["k"]}}, "aws_mode": []}

    def _capture(state, *, overnight=False):
        assert overnight is True
        order.append("yeses captured")
        return copied

    monkeypatch.setattr(kept_session_yeses, "capture", _capture)
    monkeypatch.setattr(restart_resume, "write_intent", lambda names: None)
    monkeypatch.setattr(restart_resume, "write_last_stop", lambda names, **_kw: None)
    monkeypatch.setattr(crew_api_approvals, "finish_writes_before_restart", AsyncMock())
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._shutdown_is_restart = restart
    orch.dashboard_state._shutdown_is_overnight = overnight
    orch.sessions = _mock_sessions()
    orch.sessions.close_all = AsyncMock(side_effect=lambda *_a, **_k: order.append("close"))

    await orch._shutdown()

    if kept:
        assert order.index("yeses captured") < order.index("close"), order
        assert orch._overnight_yeses is copied
    else:
        assert "yeses captured" not in order, order
        assert getattr(orch, "_overnight_yeses", None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", [True, False], ids=["overnight-relaunch", "other-stop"])
async def test_the_exit_writes_the_overnight_yeses_right_before_the_wake_marks(
    monkeypatch, seams, kept  # noqa: F811
):
    """Among the last steps, as the in-place restart writes them; a stop that copied
    none writes none."""
    from kiro_crew.dashboard import kept_session_yeses, kept_wake_marks

    order: list[str] = []
    no_exit = _graceful_exit_seams(monkeypatch)
    no_exit._exit.side_effect = lambda _code: order.append("exit")
    orch = _bare_orchestrator()
    orch.dashboard_state = SimpleNamespace(_bind_refused_stop=False)
    copied = {"at": 0, "chats": {"cut": {"session": "s", "kinds": ["k"]}}, "aws_mode": []}
    if kept:
        orch._overnight_yeses = copied

    async def _save(state, captured) -> None:
        assert state is orch.dashboard_state and captured is copied
        order.append("yeses saved")

    async def _marks(_state) -> None:
        order.append("marks saved")

    monkeypatch.setattr(kept_session_yeses, "save_before_restart", _save)
    monkeypatch.setattr(kept_wake_marks, "save_at_exit", _marks)

    await orch._shutdown_and_exit()

    expected = ["yeses saved", "marks saved", "exit"] if kept else ["marks saved", "exit"]
    assert order == expected


@pytest.mark.asyncio
async def test_the_boot_after_a_stop_resumes_nothing_on_its_own(tmp_path, monkeypatch):
    """An operator who stops the gateway to end runaway turns must not see them re-run.

    The stop's record is real on disk, and the boot's own resume reads none of it.
    """
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    started = MagicMock(return_value=(202, {"total": 1}))
    monkeypatch.setattr(chat_resume_all, "start_resume_all", started)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"runaway": SimpleNamespace(_turn_in_flight_generation=3)}

    await orch._shutdown()
    await restart_resume.resume_after_restart(orch.dashboard_state)

    assert restart_resume.read_last_stop() == ["runaway"]
    assert not (tmp_path / "boot.json").exists()
    started.assert_not_called()


@pytest.mark.asyncio
async def test_a_shutdown_with_no_running_chat_clears_the_last_stops_record(tmp_path, monkeypatch):
    """The record names the LAST stop's chats only, so ``kirocrew resume`` never reaches older ones."""
    from kiro_crew.dashboard import restart_resume

    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    restart_resume.write_last_stop(["cut-by-an-earlier-stop"])
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"idle": SimpleNamespace(_turn_in_flight_generation=0)}

    await orch._shutdown()

    assert restart_resume.read_last_stop() == []


@pytest.mark.asyncio
async def test_a_stop_waits_for_approval_writes_once_after_the_closes(tmp_path, monkeypatch):
    """Recording the cut chats must not spend the stop's budget on a second approval-write wait."""
    from kiro_crew.dashboard import crew_api_approvals, restart_resume

    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    order: list[str] = []
    monkeypatch.setattr(
        crew_api_approvals,
        "finish_writes_before_restart",
        AsyncMock(side_effect=lambda *_a: order.append("restart wait")),
    )
    monkeypatch.setattr(
        crew_api_approvals,
        "finish_writes_before_exit",
        AsyncMock(side_effect=lambda *_a: order.append("stop wait")),
    )
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"cut": SimpleNamespace(_turn_in_flight_generation=1)}
    orch.sessions = _mock_sessions()
    orch.sessions.close_all = AsyncMock(side_effect=lambda *_a, **_k: order.append("close"))

    await orch._shutdown()

    assert order.count("stop wait") == 1 and "restart wait" not in order, order
    assert order.index("close") < order.index("stop wait"), order


@pytest.mark.asyncio
async def test_a_restart_still_waits_for_approval_writes_after_recording(tmp_path, monkeypatch):
    """A restart still waits for approval writes once it has recorded the cut chats."""
    from kiro_crew.dashboard import crew_api_approvals, restart_resume

    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    waited = AsyncMock()
    monkeypatch.setattr(crew_api_approvals, "finish_writes_before_restart", waited)
    state = SimpleNamespace(_slots={"cut": SimpleNamespace(_turn_in_flight_generation=1)})

    await restart_resume.record_running_slots(state)

    waited.assert_awaited_once_with(state)
    assert restart_resume.take_intent() == frozenset({"cut"})


def _hints(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.dashboard.restart_resume" and "kirocrew resume" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_the_boot_after_a_stop_logs_how_many_chats_it_cut_and_kirocrew_resume(
    tmp_path, monkeypatch, caplog
):
    """A service manager's stop and start prints nothing, so the boot's log names the cut chats."""
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    started = MagicMock(return_value=(202, {"total": 0}))
    monkeypatch.setattr(chat_resume_all, "start_resume_all", started)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {
        "cut-a": SimpleNamespace(_turn_in_flight_generation=1),
        "cut-b": SimpleNamespace(_turn_in_flight_generation=2),
        "idle": SimpleNamespace(_turn_in_flight_generation=0),
    }
    await orch._shutdown()
    stopped_at = 1_700_000_000
    os.utime(tmp_path / "stop.json", (stopped_at, stopped_at))

    # The level a default gateway gives the ``kiro_crew`` logger: the line must survive it.
    default_level = getattr(logging, AgentConfig().log_level)
    with caplog.at_level(default_level, logger="kiro_crew"):
        await restart_resume.resume_after_restart(orch.dashboard_state)

    stopped = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stopped_at))
    assert _hints(caplog) == [
        f"2 chat(s) were cut by the last stop ({stopped}). To resume them, run: kirocrew resume"
    ]
    started.assert_not_called()
    assert restart_resume.read_last_stop() == ["cut-a", "cut-b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [None, b"[]", b"not json"])
async def test_a_boot_with_no_stop_record_or_an_empty_one_logs_no_hint(
    tmp_path, monkeypatch, caplog, record
):
    from kiro_crew.dashboard import restart_resume

    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    if record is not None:
        (tmp_path / "stop.json").write_bytes(record)

    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.restart_resume"):
        await restart_resume.resume_after_restart(SimpleNamespace(_slots={}))

    assert _hints(caplog) == []


@pytest.mark.asyncio
async def test_the_update_boot_that_resumes_the_stops_chats_logs_no_hint(
    tmp_path, monkeypatch, caplog
):
    """That boot resumes the chats itself, so telling the operator to resume them would be wrong."""
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    started = MagicMock(return_value=(202, {"total": 1}))
    monkeypatch.setattr(chat_resume_all, "start_resume_all", started)
    monkeypatch.setattr(restart_resume, "running_build", lambda: "1.0.0")
    restart_resume.write_last_stop(["cut"])
    monkeypatch.setattr(restart_resume, "running_build", lambda: "2.0.0")

    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.restart_resume"):
        await restart_resume.resume_after_restart(SimpleNamespace(_slots={}))

    assert started.call_args.kwargs["only"] == frozenset({"cut"})
    assert _hints(caplog) == []


@pytest.mark.asyncio
async def test_an_unreadable_stop_record_leaves_the_planned_restarts_resume_alone(
    tmp_path, monkeypatch, caplog
):
    """The planned restart's record is deleted before its one attempt, so the hint must not spend it."""
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    # A directory where the record should be: opening it raises OSError on every platform.
    (tmp_path / "stop.json").mkdir()
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    restart_resume.write_intent(["restarted"])
    started = MagicMock(return_value=(202, {"total": 1}))
    monkeypatch.setattr(chat_resume_all, "start_resume_all", started)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.restart_resume"):
        await restart_resume.resume_after_restart(SimpleNamespace(_slots={}))

    assert started.call_args.kwargs["only"] == frozenset({"restarted"})
    assert "Could not log the last stop's record" in caplog.text
