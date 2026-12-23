"""What the gateway's graceful shutdown records for ``kirocrew resume``, and what the next boot replays.

On the same version the boot resumes the stop's chats when the stop left no
user-stop mark (a service manager's SIGTERM, a host reboot), and none of them
after a stop the user chose (``kirocrew stop``, the desktop Quit, Ctrl+C).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_gateway_helpers import _mock_context_builder  # noqa: F401
from slack_gateway_helpers import _restore_update_check_cache  # noqa: F401
from slack_gateway_helpers import _make_orchestrator, _mock_dashboard_state, _mock_sessions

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
        restart_resume,
        "write_last_stop",
        lambda names, held=None: order.append(f"record {names}"),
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
        restart_resume,
        "write_last_stop",
        lambda names, held=None: order.append(f"record {names}"),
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


@pytest.fixture
def stop_home(tmp_path, monkeypatch):
    """A data home for the stop's records and the user-stop mark; the resume run is a recorder.

    The run starts the resumed turn of every chat it is asked for, as a task of its
    own on the slot, and reports each through ``on_resumed`` as the real one does,
    except the names in ``refused``: those it skips, as it does a chat that is no
    longer interrupted or has a message queued. A test raises ``_turns_started``
    itself when the resumed turn is counted.
    """
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "boot.json")
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    refused: set[str] = set()

    def run(state, _claims, **kwargs):
        on_resumed = kwargs.get("on_resumed")
        for name in kwargs["order"]:
            if name in refused:
                continue
            slot = getattr(state, "_slots", {}).get(name)
            if slot is not None:
                slot.task = asyncio.get_running_loop().create_future()
            if on_resumed is not None:
                on_resumed(name)
        return 202, {"total": len(kwargs["order"])}

    started = MagicMock(side_effect=run)
    monkeypatch.setattr(chat_resume_all, "start_resume_all", started)
    return SimpleNamespace(path=tmp_path / "stop.json", started=started, refused=refused)


def _new_process() -> None:
    """The next process image: it decides the boot verdict again (``kept_grants``)."""
    from kiro_crew import kept_grants

    kept_grants._reset_for_tests()


def _cut_by_a_stop(*names: str):
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {
        name: SimpleNamespace(_turn_in_flight_generation=3) for name in names
    }
    return orch


async def _boot(state, started) -> frozenset[str] | None:
    """Run the boot's resume step in a new process; the names it resumed, ``None`` for none."""
    from kiro_crew.dashboard import restart_resume

    _new_process()
    started.reset_mock()
    await restart_resume.resume_after_restart(state)
    return started.call_args.kwargs["only"] if started.called else None


@pytest.mark.asyncio
async def test_the_boot_after_a_stop_the_user_chose_resumes_nothing(stop_home, caplog):
    """An operator who stops the gateway to end runaway turns must not see them re-run.

    ``kirocrew stop`` writes the user-stop mark before it signals the gateway
    (``kept_grants.run_user_stop``), as the desktop Quit and Ctrl+C write the same
    mark (``test_kept_grants.TestEveryUserStopMarks``). The stop's record is real on
    disk, the boot's own resume reads none of it, the line naming ``kirocrew resume``
    is logged, and that command still has the chats.
    """
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import restart_resume

    orch = _cut_by_a_stop("runaway")
    # The CLI's signal lands; the gateway's own graceful shutdown follows.
    kept_grants.run_user_stop(lambda: None, via="cli")

    await orch._shutdown()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.restart_resume"):
        assert await _boot(orch.dashboard_state, stop_home.started) is None

    assert restart_resume.read_last_stop() == ["runaway"]
    assert _hints(caplog) and "1 chat(s)" in _hints(caplog)[0]
    # The boot decided once: a later boot, with the mark gone, resumes nothing either.
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
    assert await _boot(orch.dashboard_state, stop_home.started) is None


@pytest.mark.asyncio
async def test_the_boot_after_a_stop_nobody_chose_resumes_its_chats_once(stop_home):
    """A service manager's restart (a bare SIGTERM, no user-stop mark) on the same build.

    The next boot resumes the chats the stop cut, in one run, marks the record
    ``boot_seen``, and a second boot resumes nothing. ``kirocrew resume`` still has them.
    """
    from kiro_crew.dashboard import restart_resume

    orch = _cut_by_a_stop("long-build", "review-loop")
    await orch._shutdown()
    assert "user_stop" not in json.loads(stop_home.path.read_text())

    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset(
        {"long-build", "review-loop"}
    )
    kwargs = stop_home.started.call_args.kwargs
    assert kwargs["order"] == ["long-build", "review-loop"]
    assert kwargs["user_origin"] is False
    assert stop_home.started.call_count == 1
    assert json.loads(stop_home.path.read_text())["boot_seen"] is True
    # A crash during the resume, then another boot: nothing runs twice.
    assert await _boot(orch.dashboard_state, stop_home.started) is None
    assert restart_resume.read_last_stop() == ["long-build", "review-loop"]


@pytest.mark.asyncio
async def test_a_user_stop_whose_mark_an_earlier_boot_consumed_still_resumes_nothing(stop_home):
    """The record carries the mark: a boot that consumed it and died before its resume
    step leaves the boot after it nothing to resume."""
    from kiro_crew import kept_grants

    orch = _cut_by_a_stop("runaway")
    assert kept_grants.mark_user_stop("cli")
    await orch._shutdown()
    assert json.loads(stop_home.path.read_text())["user_stop"] is True

    # The next boot reads the verdict (its grants' restore), then dies.
    _new_process()
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP

    assert await _boot(orch.dashboard_state, stop_home.started) is None


@pytest.mark.asyncio
async def test_a_mark_that_lands_after_the_record_still_holds_the_resume_back(stop_home):
    """Ctrl+C writes its mark on a thread while the stop starts: a record written first
    carries no ``user_stop``, and the boot's own verdict still holds the chats back."""
    from kiro_crew import kept_grants

    orch = _cut_by_a_stop("runaway")
    await orch._shutdown()
    assert kept_grants.mark_user_stop("ctrl_c")

    assert await _boot(orch.dashboard_state, stop_home.started) is None


@pytest.mark.asyncio
async def test_a_late_mark_an_earlier_boot_consumed_still_resumes_nothing(stop_home):
    """The mark lands after the record, and the boot that consumes it dies before its
    resume step: the verdict wrote the user's stop into the record before it deleted
    the mark, keeping the record's age, so the boot after it resumes nothing."""
    from kiro_crew import kept_grants

    orch = _cut_by_a_stop("runaway")
    await orch._shutdown()
    assert "user_stop" not in json.loads(stop_home.path.read_text())
    stopped = os.stat(stop_home.path).st_mtime - 600
    os.utime(stop_home.path, (stopped, stopped))
    assert kept_grants.mark_user_stop("ctrl_c")

    # The next boot reads the verdict (its grants' restore), then dies.
    _new_process()
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
    assert not kept_grants.user_stop_marked()
    record, age = json.loads(stop_home.path.read_text()), os.stat(stop_home.path).st_mtime

    assert await _boot(orch.dashboard_state, stop_home.started) is None
    assert record.get("user_stop") is True
    assert age == pytest.approx(stopped, abs=1)


@pytest.mark.asyncio
async def test_a_stop_record_the_verdict_cannot_rewrite_still_ends_the_mark(stop_home, monkeypatch):
    """The verdict never raises and the mark still goes, so the grants end as they
    do with no stop record; the boot that read the verdict resumes nothing."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import restart_resume

    orch = _cut_by_a_stop("runaway")
    await orch._shutdown()
    assert kept_grants.mark_user_stop("ctrl_c")

    def refuse(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(restart_resume, "_rewrite_last_stop", refuse)
    _new_process()
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
    assert not kept_grants.user_stop_marked()

    stop_home.started.reset_mock()
    await restart_resume.resume_after_restart(orch.dashboard_state)
    assert not stop_home.started.called


def test_the_verdict_writes_the_stop_records_while_the_mark_is_on_disk(stop_home, monkeypatch):
    """A boot that dies between the two steps leaves the mark for the next boot."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import restart_resume

    marked: list[bool] = []
    monkeypatch.setattr(
        restart_resume, "record_user_stop", lambda: marked.append(kept_grants.user_stop_marked())
    )
    assert kept_grants.mark_user_stop("ctrl_c")
    _new_process()
    assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
    assert marked == [True]


@pytest.mark.asyncio
async def test_a_stop_record_past_thirty_minutes_resumes_nothing_without_a_mark(stop_home):
    from kiro_crew.dashboard import restart_resume

    orch = _cut_by_a_stop("cut")
    await orch._shutdown()
    then = time.time() - restart_resume._INTENT_MAX_AGE_SECS - 60
    os.utime(stop_home.path, (then, then))

    assert await _boot(orch.dashboard_state, stop_home.started) is None


@pytest.mark.asyncio
async def test_a_boot_seen_that_cannot_be_written_resumes_nothing_without_a_mark(
    stop_home, monkeypatch
):
    from kiro_crew.dashboard import restart_resume

    orch = _cut_by_a_stop("cut")
    await orch._shutdown()

    def refuse(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(restart_resume, "_rewrite_last_stop", refuse)

    assert await _boot(orch.dashboard_state, stop_home.started) is None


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
async def test_the_boot_after_a_user_stop_logs_how_many_chats_it_cut_and_kirocrew_resume(
    tmp_path, monkeypatch, caplog
):
    """A script's ``kirocrew stop`` and start prints nothing, so the boot's log names the chats."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert kept_grants.mark_user_stop("cli")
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


# -- the loop guard: a turn whose own command restarts the service --


class _Slot(SimpleNamespace):
    """A chat slot the loop guard can hold a weak reference to, as it does a real one."""


def _stop_again(state) -> object:
    """Another graceful stop of the same process's chats (a new orchestrator, same slots)."""
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = state._slots
    return orch


@pytest.mark.asyncio
async def test_a_chat_cut_again_in_its_resumed_turn_is_left_for_kirocrew_resume(stop_home, caplog):
    """A resumed turn whose own command restarts the service is cut once more, logged,
    and not resumed a second time. A chat whose resumed turn ended, and that a person
    sent a turn since, resumes after that same stop as any other."""
    from kiro_crew.dashboard import restart_resume

    looping = _Slot(_turn_in_flight_generation=1, _turns_started=4)
    finished = _Slot(_turn_in_flight_generation=1, _turns_started=7)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"looping": looping, "finished": finished}

    # A service manager's restart, then the boot resumes both.
    await orch._shutdown()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset(
        {"looping", "finished"}
    )
    # The resumed turns are counted; "finished" ends its own and its person sends
    # another, which runs as a task of its own.
    looping._turns_started = 5
    finished._turns_started = 9
    finished.task = asyncio.get_running_loop().create_future()

    # The looping turn's command restarts the service again: no mark.
    await _stop_again(orch.dashboard_state)._shutdown()
    record = json.loads(stop_home.path.read_text())
    assert record["held"] == ["looping"]
    assert "user_stop" not in record

    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.restart_resume"):
        assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"finished"})
    hints = _hints(caplog)
    assert len(hints) == 1, hints
    assert hints[0].startswith("1 chat(s) were cut by the last stop (") and (
        "not resumed again" in hints[0]
    )
    assert hints[0].endswith("To resume them, run: kirocrew resume")
    assert restart_resume.read_last_stop() == ["finished", "looping"]


@pytest.mark.asyncio
async def test_every_held_chat_logs_one_line_and_resumes_nothing(stop_home, caplog):
    looping = _Slot(_turn_in_flight_generation=1, _turns_started=0)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"looping": looping}

    await orch._shutdown()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"looping"})
    # The run started its resumed turn, and the next stop cuts it in that turn.
    looping._turns_started = 1
    await _stop_again(orch.dashboard_state)._shutdown()

    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.restart_resume"):
        assert await _boot(orch.dashboard_state, stop_home.started) is None
    hints = _hints(caplog)
    assert len(hints) == 1 and "not resumed again" in hints[0], hints


@pytest.mark.asyncio
async def test_a_chat_whose_resume_the_run_refused_resumes_after_the_next_stop(stop_home):
    """The person typed into the chat before the run reached it, so the run skipped its
    resume: the turn the next stop with no mark cuts is the person's, never a resumed
    one, so that chat is not held and the boot after that stop resumes it."""
    typed = _Slot(_turn_in_flight_generation=1, _turns_started=4)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"typed": typed}

    await orch._shutdown()
    stop_home.refused.add("typed")
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"typed"})
    # The person's own turn starts, and a service restart cuts it.
    typed._turns_started = 5
    await _stop_again(orch.dashboard_state)._shutdown()
    assert "held" not in json.loads(stop_home.path.read_text())

    stop_home.refused.clear()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"typed"})


@pytest.mark.asyncio
async def test_a_resumed_turn_that_ended_before_it_was_counted_holds_nothing(stop_home):
    """The run dispatched the chat, but its resumed turn ended before it was counted (a
    failed session start, a Stop during its cold start). The person's next turn is the
    one the next stop with no mark cuts, so that chat is not held."""
    failed = _Slot(_turn_in_flight_generation=1, _turns_started=4)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"failed": failed}

    await orch._shutdown()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"failed"})
    failed.task.set_result(None)  # the resumed turn ends uncounted
    # The person's own turn: a new task, and the count the resumed turn never took.
    failed.task = asyncio.get_running_loop().create_future()
    failed._turns_started = 5
    await _stop_again(orch.dashboard_state)._shutdown()
    assert "held" not in json.loads(stop_home.path.read_text())

    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"failed"})


@pytest.mark.asyncio
async def test_a_resumed_turn_cut_before_it_was_counted_is_not_held(stop_home):
    """A stop during the resumed turn's cold start, before it was counted: the turn ran
    nothing that could stop the gateway, so the boot after that stop resumes it."""
    cold = _Slot(_turn_in_flight_generation=1, _turns_started=2)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"cold": cold}

    await orch._shutdown()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"cold"})
    await _stop_again(orch.dashboard_state)._shutdown()
    assert "held" not in json.loads(stop_home.path.read_text())


@pytest.mark.asyncio
async def test_a_turn_counted_while_the_resume_waits_for_the_mcp_apply_is_not_the_resumed_one(
    stop_home,
):
    """The boot's resume waits for its MCP apply (``live_manager.wait_for_boot_apply``),
    and a turn of the chat is counted meanwhile, one cut again so the chat is still
    interrupted. The guard counts from where the run starts: the resumed turn, cut by
    the next stop before it was counted, is not held."""
    from kiro_crew.dashboard import restart_resume
    from kiro_crew.mcp_gateway import live_manager
    from kiro_crew.testing.wait import await_until, until_parked

    chat = _Slot(_turn_in_flight_generation=1, _turns_started=4)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"chat": chat}
    await orch._shutdown()

    _new_process()
    live_manager.hold_starts_until_boot_apply()
    resume = asyncio.create_task(restart_resume.resume_after_restart(orch.dashboard_state))
    await until_parked(live_manager._BOOT_APPLY)
    chat._turns_started = 5  # counted during the wait, not the run's
    live_manager.release_boot_apply_hold()
    await await_until(resume, what="the resume")
    assert stop_home.started.call_args.kwargs["only"] == frozenset({"chat"})

    await _stop_again(orch.dashboard_state)._shutdown()
    assert "held" not in json.loads(stop_home.path.read_text())


class _TurnSlot(_Slot):
    """A slot that numbers its turns as the real one does: every new task is a new
    generation, and a retry the turn queued for itself keeps the turn's first one."""

    _task = None

    @property
    def task(self):
        return self._task

    @task.setter
    def task(self, value) -> None:
        if value is not None and value is not self._task:
            self._turn_generation += 1
        self._task = value

    def _turn_lineage_generation(self) -> int:
        from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

        return _ChatSlot._turn_lineage_generation(self)

    def retry_own_turn(self) -> None:
        """The turn again as a new task, as ``queue_drain`` starts a recovery replay."""
        lineage = self._turn_lineage_generation()
        self.task = asyncio.get_running_loop().create_future()
        self._turn_lineage = (self._turn_generation, lineage)
        self._turns_started += 1


@pytest.mark.asyncio
async def test_a_resumed_turn_retried_after_its_process_died_is_still_held(stop_home):
    """The resumed turn's agent process dies and the turn retries itself as a new task.
    That retry is the same turn: when its command restarts the service, the chat is
    held, and the boot after resumes nothing."""
    chat = _TurnSlot(
        _turn_in_flight_generation=1, _turns_started=4, _turn_generation=2, _turn_lineage=(0, 0)
    )
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"chat": chat}

    await orch._shutdown()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"chat"})
    chat._turns_started = 5  # the resumed turn is counted
    chat.retry_own_turn()  # its process died; the replay takes the slot

    await _stop_again(orch.dashboard_state)._shutdown()
    assert json.loads(stop_home.path.read_text())["held"] == ["chat"]
    assert await _boot(orch.dashboard_state, stop_home.started) is None


@pytest.mark.asyncio
async def test_a_persons_turn_after_a_retried_resumed_turn_is_not_held(stop_home):
    """The retried resumed turn ended and a person sent a turn since: that turn is not
    the resumed one, so the boot after the stop that cuts it resumes the chat."""
    chat = _TurnSlot(
        _turn_in_flight_generation=1, _turns_started=4, _turn_generation=2, _turn_lineage=(0, 0)
    )
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"chat": chat}

    await orch._shutdown()
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"chat"})
    chat._turns_started = 5
    chat.retry_own_turn()
    chat.task = asyncio.get_running_loop().create_future()  # the person's own turn
    chat._turns_started += 1

    await _stop_again(orch.dashboard_state)._shutdown()
    assert "held" not in json.loads(stop_home.path.read_text())
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"chat"})


@pytest.mark.asyncio
@pytest.mark.parametrize("starts, held", [(True, ["chat"]), (False, [])])
async def test_the_real_resume_run_tells_the_guard_only_a_turn_it_started(
    tmp_path, monkeypatch, starts, held
):
    """Through the real ``start_resume_all``: a dispatch that started the resumed turn
    is kept and held once that turn is counted; one that started nothing (the queue
    drain lost its entry) is not kept."""
    from chat_resume_all_helpers import _drain, _frames, _interrupted
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers, chat_resume_all, restart_resume

    monkeypatch.setattr(chat_handlers, "sel", lambda: MagicMock())
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat")
    _interrupted(slot)
    loop = asyncio.get_running_loop()

    async def start(_state, started_slot):
        if not starts:
            return False
        started_slot.task = loop.create_future()
        return True

    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", start)
    on_resumed = restart_resume._guard_resumed(state, ["chat"])
    _frames(state)
    status, _body = chat_resume_all.start_resume_all(
        state, {"app": ""}, only=frozenset({"chat"}), on_resumed=on_resumed
    )
    assert status == 202
    await _drain(state)
    if starts:
        slot._turns_started += 1  # the dispatch gates count the resumed turn

    assert restart_resume._held_by_loop_guard(state, ["chat"]) == held
    if starts:
        slot.task.set_result(None)


@pytest.mark.asyncio
async def test_a_chat_resumed_after_a_user_stop_on_an_update_is_not_guarded(stop_home, monkeypatch):
    """The guard is for this rule's resumes: a chat an update boot resumed after a stop
    the user chose resumes after the next stop on another build, as on ``main``."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import restart_resume

    build = SimpleNamespace(value="1.0.0")
    monkeypatch.setattr(restart_resume, "running_build", lambda: build.value)
    slot = _Slot(_turn_in_flight_generation=1, _turns_started=0)
    orch = _make_orchestrator()
    orch.dashboard_state = _mock_dashboard_state()
    orch.dashboard_state._slots = {"cut": slot}

    assert kept_grants.mark_user_stop("cli")
    await orch._shutdown()
    build.value = "2.0.0"
    assert await _boot(orch.dashboard_state, stop_home.started) == frozenset({"cut"})
    slot._turns_started = 1

    await _stop_again(orch.dashboard_state)._shutdown()
    assert "held" not in json.loads(stop_home.path.read_text())


@pytest.mark.asyncio
async def test_a_held_chat_resumes_on_another_build_as_after_any_update(stop_home, monkeypatch):
    from kiro_crew.dashboard import restart_resume

    monkeypatch.setattr(restart_resume, "running_build", lambda: "1.0.0")
    restart_resume.write_last_stop(["looping", "other"], ["looping"])
    monkeypatch.setattr(restart_resume, "running_build", lambda: "2.0.0")

    assert await _boot(SimpleNamespace(_slots={}), stop_home.started) == frozenset(
        {"looping", "other"}
    )


@pytest.mark.asyncio
async def test_the_open_tab_restore_builds_a_held_chat_the_boot_does_not_resume(stop_home):
    """A held chat is built past the restore's budget, so ``kirocrew resume``, which
    acts only on built tabs, reaches it; the boot still resumes only the other one."""
    from kiro_crew.dashboard import restart_resume

    restart_resume.write_last_stop(["looping", "other"], ["looping"])
    _new_process()

    assert restart_resume.recorded_slot_names() == frozenset({"looping", "other"})
    assert restart_resume.take_stop_cut_by_update_ordered() == ["other"]
