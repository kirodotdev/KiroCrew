"""A stop the session's own agent makes does not hold the session.

``monitor_stop`` from the agent records ``USER_STOP`` with the reason
``agent_stop``. After it, the same session's own ``monitor_watch`` or
``monitor_start`` may arm again, for any target, the stopped one included. A
record a person stopped from the dashboard (``user_stop``), old ones included,
still refuses every re-arm, and the work-ledger patrol still refuses over both.
The stopped record goes to the stop log when the stop commits, so replacing it
loses no record.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from watches_part import watches_part_off  # noqa: F401 -- per-watch identity pinned off

from kiro_crew import autonudge_authz, mcp_core, session_directive
from kiro_crew.autonudge import AutoNudgeService, MonitorUpdateConflict, _stopped_row_is_replaceable
from kiro_crew.dashboard import session_directive_apply_monitor as apply_monitor
from kiro_crew.dashboard.handlers.autonudge import _redact_monitor_value
from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied
from kiro_crew.mcp_tools import control
from kiro_crew.monitoring.models import (
    MONITOR_REPLACE_IN_FLIGHT,
    MONITOR_RETARGET_IN_FLIGHT,
    MONITOR_STOP_AGENT,
    MONITOR_STOP_USER,
    MonitorBudgets,
    MonitorOutcome,
    agent_stop_admits_rearm,
    monitor_state_public_dict,
    retained_outcome_blocks_rearm,
)

SLOT = "chat-1-123"
PR_A = "https://github.com/acme/widgets/pull/123"
PR_B = "https://github.com/acme/widgets/pull/456"


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture()
def sel_sink(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    sink = MagicMock()
    monkeypatch.setattr(autonudge_authz, "sel", lambda: sink)
    return sink


async def _arm(svc: AutoNudgeService, target: str, **kwargs: Any) -> Any:
    return await svc.add_monitor(
        slot_key=SLOT,
        kind="github_pull_request",
        target=target,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(),
        **kwargs,
    )


async def _rearm(svc: AutoNudgeService, target: str, **kwargs: Any) -> Any:
    """Exactly what ``_monitor_watch`` asks the service for at the turn boundary."""
    return await _arm(svc, target, replace_existing=False, replace_stopped=True, **kwargs)


async def _agent_stop(svc: AutoNudgeService, loop_id: str) -> Any:
    loop, error, _status = await autonudge_authz.authorize_and_stop_monitor(
        svc=svc,
        loop_id=loop_id,
        session_key=SLOT,
        source="mcp-directive",
        caller="session-directive",
        user_reason="merged; watching the next one",
        by_agent=True,
    )
    assert error is None
    return loop


def _stop_lines(base: Path) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for path in base.rglob("autonudge_stops.jsonl"):
        lines += [json.loads(line) for line in path.read_text().splitlines() if line]
    return lines


class TestWhoStoppedIsRecorded:
    @pytest.mark.asyncio
    async def test_the_agent_stop_tool_records_agent_stop(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)

        stopped = await _agent_stop(svc, armed.id)

        assert stopped.monitor.outcome is MonitorOutcome.USER_STOP
        assert stopped.monitor.stopped_reason == MONITOR_STOP_AGENT

    @pytest.mark.asyncio
    async def test_the_directive_stop_goes_through_the_agent_path(
        self, tmp_path: Path, sel_sink: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
        monkeypatch.setattr(
            "kiro_crew.dashboard.session_directive_apply._binding", lambda _sk: SLOT
        )

        out = await apply_monitor._monitor_stop(None, "dashboard:chat-1", {"reason": "done"})

        assert "stopped and retained" in out
        assert svc.get_by_id(armed.id).monitor.stopped_reason == MONITOR_STOP_AGENT

    @pytest.mark.asyncio
    async def test_a_dashboard_stop_still_records_user_stop(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)

        loop, error, _ = await autonudge_authz.authorize_and_stop_monitor(
            svc=svc, loop_id=armed.id, session_key=SLOT, source="dashboard"
        )

        assert error is None
        assert loop.monitor.stopped_reason == MONITOR_STOP_USER

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_dashboard_stop_after_an_agent_stop_refuses_rearm(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        loop, error, status = await autonudge_authz.authorize_and_stop_monitor(
            svc=svc, loop_id=armed.id, session_key=SLOT, source="dashboard"
        )

        assert error is None and status == 200
        assert loop.monitor.outcome is MonitorOutcome.USER_STOP
        assert loop.monitor.stopped_reason == MONITOR_STOP_USER
        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await _rearm(svc, PR_B)

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_an_agent_stop_after_a_dashboard_stop_keeps_user_stop(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        _, error, status = await autonudge_authz.authorize_and_stop_monitor(
            svc=svc, loop_id=armed.id, session_key=SLOT, source="dashboard"
        )
        assert error is None and status == 200

        stopped = await _agent_stop(svc, armed.id)

        assert stopped.monitor.outcome is MonitorOutcome.USER_STOP
        assert stopped.monitor.stopped_reason == MONITOR_STOP_USER
        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await _rearm(svc, PR_B)

    @pytest.mark.asyncio
    async def test_an_agent_stop_of_a_paused_row_keeps_it_a_person_stop(
        self, tmp_path: Path
    ) -> None:
        """A row a person paused is already inactive; the agent's stop must not relabel it."""
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        armed.active = False

        stopped = await svc.stop_monitor(armed.id, by_agent=True)

        assert stopped.monitor.stopped_reason == MONITOR_STOP_USER


class TestTheServiceRule:
    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_agent_stop_then_another_target_is_armed_and_the_stop_is_logged(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        replacement = await _rearm(svc, PR_B)

        assert replacement.active and replacement.monitor.target == PR_B
        assert svc.get_by_slot(SLOT) is replacement
        logged = [line for line in _stop_lines(tmp_path) if line.get("loop_id") == armed.id]
        assert logged, "the stopped record must reach the stop log before it is replaced"
        assert logged[-1]["reason"] == MONITOR_STOP_AGENT
        assert logged[-1]["target"] == PR_A

    @pytest.mark.asyncio
    async def test_agent_stop_then_the_same_target_is_armed(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        replacement = await _rearm(svc, PR_A)

        assert replacement.active and replacement.id != armed.id
        assert replacement.monitor.target == PR_A

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_agent_stop_then_a_monitor_start_loop_is_armed(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        """What ``_monitor_start`` asks for: the prompt-loop add with ``replace_stopped``."""
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        loop = await svc.add(
            slot_key=SLOT,
            message="keep going",
            idle_secs=300,
            replace_existing=False,
            replace_stopped=True,
        )

        assert loop.active and svc.get_by_slot(SLOT) is loop

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_user_stop_then_a_monitor_start_loop_is_refused(self, tmp_path: Path) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await svc.stop_monitor(armed.id)

        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await svc.add(
                slot_key=SLOT,
                message="keep going",
                idle_secs=300,
                replace_existing=False,
                replace_stopped=True,
            )

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", [PR_A, PR_B])
    async def test_user_stop_then_any_target_is_refused(self, tmp_path: Path, target: str) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await svc.stop_monitor(armed.id)

        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await _rearm(svc, target)

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_dashboard_create_still_refuses_any_record(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        with pytest.raises(MonitorUpdateConflict, match="already has an automation"):
            await _arm(svc, PR_B, replace_existing=False)

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_stop_during_an_in_flight_wake_refuses_with_the_next_step(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        """The wake that is running keeps its record until it completes."""
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        armed.monitor.wake_in_flight = True
        armed.monitor.last_wake_fingerprint = "actionable-1"
        # The wake's turn started, so the stop keeps the wake open until it completes.
        svc._accepted_monitor_turns[armed.id] = "actionable-1"

        with pytest.raises(MonitorUpdateConflict) as retarget:
            await svc.update_monitor(armed.id, target=PR_B)
        assert str(retarget.value) == MONITOR_RETARGET_IN_FLIGHT
        assert "end this turn" in MONITOR_RETARGET_IN_FLIGHT

        await _agent_stop(svc, armed.id)
        with pytest.raises(MonitorUpdateConflict) as replace:
            await _rearm(svc, PR_B)
        assert str(replace.value) == MONITOR_REPLACE_IN_FLIGHT
        assert "end this turn" in MONITOR_REPLACE_IN_FLIGHT

        # The wake completes; the next turn's arm lands.
        svc.get_by_id(armed.id).monitor.wake_in_flight = False
        replacement = await _rearm(svc, PR_B)
        assert replacement.monitor.target == PR_B


def _block_stop_file(base: Path) -> Path:
    """Make the stop file unwritable while the store stays writable."""
    path = base / "logs" / "autonudge_stops.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()
    return path


class TestTheStopRecordIsKept:
    """A re-arm replaces an ``agent_stop`` row only once its stop record is saved."""

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_watch_rearm_keeps_the_row_when_the_stop_record_cannot_be_saved(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        blocked = _block_stop_file(tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        with pytest.raises(MonitorUpdateConflict, match="could not be saved"):
            await _rearm(svc, PR_B)

        kept = svc.get_by_id(armed.id)
        assert kept is not None and kept.monitor.target == PR_A
        assert kept.monitor.stopped_reason == MONITOR_STOP_AGENT

        blocked.rmdir()
        replacement = await _rearm(svc, PR_B)
        assert replacement.monitor.target == PR_B
        logged = [line for line in _stop_lines(tmp_path) if line.get("loop_id") == armed.id]
        assert logged and logged[-1]["target"] == PR_A
        assert logged[-1]["reason"] == MONITOR_STOP_AGENT

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_monitor_start_rearm_keeps_the_row_when_the_stop_record_cannot_be_saved(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        blocked = _block_stop_file(tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        with pytest.raises(MonitorUpdateConflict, match="could not be saved"):
            await svc.add(
                slot_key=SLOT,
                message="keep going",
                idle_secs=300,
                replace_existing=False,
                replace_stopped=True,
            )

        assert svc.get_by_id(armed.id) is not None
        blocked.rmdir()
        loop = await svc.add(
            slot_key=SLOT,
            message="keep going",
            idle_secs=300,
            replace_existing=False,
            replace_stopped=True,
        )
        assert svc.get_by_slot(SLOT) is loop
        logged = [line for line in _stop_lines(tmp_path) if line.get("loop_id") == armed.id]
        assert logged and logged[-1]["target"] == PR_A

    @pytest.mark.asyncio
    async def test_a_rearm_does_not_record_the_stop_twice(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        # A re-arm refused after the record check, then one that lands.
        with pytest.raises(ValueError):
            await svc.add_monitor(
                slot_key=SLOT,
                kind="github_pull_request",
                target=PR_B,
                objective="no-such-objective",
                cadence_secs=60,
                budgets=MonitorBudgets(),
                replace_existing=False,
                replace_stopped=True,
            )
        await _rearm(svc, PR_B)

        logged = [line for line in _stop_lines(tmp_path) if line.get("loop_id") == armed.id]
        assert len(logged) == 1

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_backfilled_record_is_dated_from_the_stop(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        blocked = _block_stop_file(tmp_path)
        armed = await _arm(svc, PR_A)
        stopped = await _agent_stop(svc, armed.id)
        stopped_at = stopped.monitor.stopped_at
        blocked.rmdir()

        await _rearm(svc, PR_B)

        logged = [line for line in _stop_lines(tmp_path) if line.get("loop_id") == armed.id]
        assert len(logged) == 1
        assert logged[0]["ts"] == int(stopped_at)

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_an_earlier_line_for_the_same_loop_does_not_count(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        """Only a line for this very stop (reason and stopped_at) counts as on file."""
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        blocked = _block_stop_file(tmp_path)
        stopped = await _agent_stop(svc, armed.id)
        blocked.rmdir()
        blocked.write_text(
            json.dumps({"loop_id": armed.id, "reason": "session_close", "target": PR_A}) + "\n"
        )

        await _rearm(svc, PR_B)

        mine = [
            line
            for line in _stop_lines(tmp_path)
            if line.get("loop_id") == armed.id and line.get("reason") == MONITOR_STOP_AGENT
        ]
        assert len(mine) == 1
        assert mine[0]["stopped_at"] == int(stopped.monitor.stopped_at)

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_backfill_after_a_partial_line_is_readable(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        blocked = _block_stop_file(tmp_path)
        await _agent_stop(svc, armed.id)
        blocked.rmdir()
        blocked.write_text('{"loop_id": "torn')

        await _rearm(svc, PR_B)

        text = blocked.read_text()
        records = []
        for line in text.splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
        assert any(
            r.get("loop_id") == armed.id and r.get("reason") == MONITOR_STOP_AGENT for r in records
        )

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_the_record_is_synced_before_the_row_is_replaced(
        self, tmp_path: Path, sel_sink: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import autonudge_stop_log

        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)
        stop_file = tmp_path / "logs" / "autonudge_stops.jsonl"
        opened: dict[int, tuple[str, int]] = {}
        synced: list[tuple[str, int]] = []
        real_os = autonudge_stop_log.os

        class _Os:
            """The stop-log module's own ``os``, noting which file each fsync syncs."""

            def __getattr__(self, name: str) -> Any:
                return getattr(real_os, name)

            def open(self, path: str, flags: int, *args: Any) -> int:
                fd = real_os.open(path, flags, *args)
                opened[fd] = (str(path), flags)
                return fd

            def fsync(self, fd: int) -> None:
                synced.append(opened.get(fd, ("", 0)))
                real_os.fsync(fd)

        with monkeypatch.context() as mp:
            mp.setattr(autonudge_stop_log, "os", _Os())
            await _rearm(svc, PR_B)

        # Synced through a handle with write access, which Windows needs to flush.
        assert any(
            path == str(stop_file) and flags & (os.O_RDWR | os.O_WRONLY) for path, flags in synced
        )

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_failed_sync_keeps_the_row(
        self, tmp_path: Path, sel_sink: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import autonudge_stop_log

        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        def _fail(_fd: int) -> None:
            raise OSError("sync failed")

        class _Os:
            def __getattr__(self, name: str) -> Any:
                return getattr(os, name)

            fsync = staticmethod(_fail)

        with monkeypatch.context() as mp:
            mp.setattr(autonudge_stop_log, "os", _Os())
            with pytest.raises(MonitorUpdateConflict, match="could not be saved"):
                await _rearm(svc, PR_B)

        assert svc.get_by_id(armed.id) is not None

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_the_default_patrol_does_not_replace_an_agent_stopped_watch(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        """Only the session's own re-arm passes over its agent stop."""
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        await _agent_stop(svc, armed.id)

        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await svc.add(
                slot_key=SLOT,
                message="patrol",
                idle_secs=300,
                replace_existing=False,
                replace_stopped=True,
                default_patrol=True,
            )

        assert svc.get_by_id(armed.id) is not None

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_failed_store_write_leaves_the_watch_running(
        self, tmp_path: Path, sel_sink: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)

        async def _fail(*_a: Any, **_k: Any) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as mp:
            mp.setattr(svc, "_persist_staged_monitor_locked", _fail)
            with pytest.raises(OSError):
                await svc.stop_monitor(armed.id, by_agent=True)

        assert svc.get_by_id(armed.id).active
        with pytest.raises(MonitorUpdateConflict, match="already has an automation"):
            await _rearm(svc, PR_B)

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("paused", [False, True])
    async def test_a_person_stop_or_pause_is_refused_without_a_write(
        self, tmp_path: Path, sel_sink: MagicMock, paused: bool
    ) -> None:
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        if paused:
            armed.active = False
            await svc.stop_monitor(armed.id, by_agent=True)
        else:
            await svc.stop_monitor(armed.id)
        before = len(_stop_lines(tmp_path))

        with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
            await _rearm(svc, PR_B)

        assert len(_stop_lines(tmp_path)) == before
        assert svc.get_by_id(armed.id).monitor.stopped_reason == MONITOR_STOP_USER


class TestARestartKeepsTheRule:
    @pytest.mark.asyncio
    async def test_an_agent_stop_survives_a_restart_with_its_rule(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc1 = AutoNudgeService(base_dir=tmp_path)
        await svc1.start()
        armed = await _arm(svc1, PR_A)
        await _agent_stop(svc1, armed.id)
        svc1.stop()

        svc2 = AutoNudgeService(base_dir=tmp_path)
        await svc2.start()
        try:
            kept = svc2.get_by_id(armed.id)
            assert kept is not None and not kept.active
            assert kept.monitor.stopped_reason == MONITOR_STOP_AGENT
            assert (await _rearm(svc2, PR_A)).monitor.target == PR_A
        finally:
            svc2.stop()

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_a_dashboard_stop_after_an_agent_stop_survives_a_restart(
        self, tmp_path: Path, sel_sink: MagicMock
    ) -> None:
        svc1 = AutoNudgeService(base_dir=tmp_path)
        await svc1.start()
        try:
            armed = await _arm(svc1, PR_A)
            await _agent_stop(svc1, armed.id)
            loop, error, status = await autonudge_authz.authorize_and_stop_monitor(
                svc=svc1, loop_id=armed.id, session_key=SLOT, source="dashboard"
            )
            assert error is None and status == 200
            assert loop.monitor.stopped_reason == MONITOR_STOP_USER
        finally:
            svc1.stop()

        svc2 = AutoNudgeService(base_dir=tmp_path)
        await svc2.start()
        try:
            kept = svc2.get_by_id(armed.id)
            assert kept is not None and not kept.active
            assert kept.monitor.outcome is MonitorOutcome.USER_STOP
            assert kept.monitor.stopped_reason == MONITOR_STOP_USER
            with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
                await _rearm(svc2, PR_B)
        finally:
            svc2.stop()

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_an_old_user_stop_record_still_refuses_after_a_restart(
        self, tmp_path: Path
    ) -> None:
        """A record written before this change says ``user_stop`` and is never relabelled."""
        svc1 = AutoNudgeService(base_dir=tmp_path)
        await svc1.start()
        armed = await _arm(svc1, PR_A)
        await svc1.stop_monitor(armed.id)
        svc1.stop()

        svc2 = AutoNudgeService(base_dir=tmp_path)
        await svc2.start()
        try:
            kept = svc2.get_by_id(armed.id)
            assert kept.monitor.stopped_reason == MONITOR_STOP_USER
            with pytest.raises(MonitorUpdateConflict, match="retained as evidence"):
                await _rearm(svc2, PR_B)
        finally:
            svc2.stop()


class TestTheOtherArmsDoNotChange:
    def _row(self, reason: str) -> Any:
        return SimpleNamespace(
            active=False,
            stopped_reason="",
            monitor=SimpleNamespace(
                outcome=MonitorOutcome.USER_STOP,
                stopped_reason=reason,
                target=PR_A,
                also_wake_on=[],
            ),
        )

    @pytest.mark.parametrize("reason", [MONITOR_STOP_AGENT, MONITOR_STOP_USER])
    def test_the_replaceable_rule_patrol_and_monitor_start_read_is_unchanged(
        self, reason: str
    ) -> None:
        """``conductor_patrol`` and ``monitor_start`` read this predicate: both still refuse."""
        assert retained_outcome_blocks_rearm(MonitorOutcome.USER_STOP, reason) is True
        assert _stopped_row_is_replaceable(self._row(reason)) is False

    def test_the_stale_wake_check_admits_an_arm_after_an_agent_stop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        row = self._row(MONITOR_STOP_AGENT)
        svc = SimpleNamespace(get_by_id=lambda _id: row, get_by_slot=lambda _s: row)
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)

        apply_monitor._refuse_stale_wake_arm(SLOT, "mon-a")

    def test_the_stale_wake_check_refuses_an_arm_after_a_person_stop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        row = self._row(MONITOR_STOP_USER)
        svc = SimpleNamespace(get_by_id=lambda _id: row, get_by_slot=lambda _s: row)
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)

        with pytest.raises(_DirectiveDenied, match="stopped by a person"):
            apply_monitor._refuse_stale_wake_arm(SLOT, "mon-a")


class TestThePredicate:
    @pytest.mark.parametrize(
        ("outcome", "reason", "admits"),
        [
            (MonitorOutcome.USER_STOP, MONITOR_STOP_AGENT, True),
            ("user_stop", "agent_stop", True),
            (MonitorOutcome.USER_STOP, MONITOR_STOP_USER, False),
            (MonitorOutcome.USER_STOP, "", False),
            (MonitorOutcome.SESSION_CLOSE, MONITOR_STOP_AGENT, False),
            ("some_future_outcome", MONITOR_STOP_AGENT, False),
            (None, MONITOR_STOP_AGENT, False),
        ],
    )
    def test_truth_table(self, outcome: Any, reason: str, admits: bool) -> None:
        assert agent_stop_admits_rearm(outcome, reason) is admits


@pytest.fixture()
def bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_core, "_autonudge_binding_key", lambda sk: SLOT)
    monkeypatch.setattr(mcp_core, "_structured_monitor_binding_key", lambda sk: SLOT)
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda *a, **k: "dashboard:chat-1")


class TestTheToolPreflight:
    async def _reading(self, tmp_path: Path, *, by_agent: bool) -> dict[str, Any]:
        """Real record -> the endpoint's serializer -> JSON, as the tool reads it."""
        svc = AutoNudgeService(base_dir=tmp_path)
        armed = await _arm(svc, PR_A)
        stopped = await svc.stop_monitor(armed.id, by_agent=by_agent)
        return json.loads(
            json.dumps(
                {
                    "enabled": True,
                    "active": False,
                    "monitor_id": stopped.id,
                    "monitor": _redact_monitor_value(monitor_state_public_dict(stopped.monitor)),
                    "autonudge_loop": None,
                }
            )
        )

    @staticmethod
    def _watch(target: str) -> str:
        return control.monitor_watch(
            "monitor_watch",
            {"kind": "github_pull_request", "target": target, "objective": "review_ready"},
        )

    @pytest.mark.asyncio
    async def test_agent_stop_then_another_target_emits_the_arm(
        self, bound: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reading = await self._reading(tmp_path, by_agent=True)
        monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

        assert session_directive.decode(self._watch(PR_B), "monitor_watch") is not None

    @pytest.mark.asyncio
    async def test_agent_stop_then_the_same_target_emits_the_arm(
        self, bound: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reading = await self._reading(tmp_path, by_agent=True)
        monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

        assert session_directive.decode(self._watch(PR_A), "monitor_watch") is not None

    @pytest.mark.asyncio
    async def test_agent_stop_then_a_monitor_start_loop_emits_the_arm(
        self, bound: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reading = await self._reading(tmp_path, by_agent=True)
        monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

        out = control.monitor_start(
            "monitor_start", {"message": f"Watch {PR_B}", "interval_secs": 300}
        )

        assert session_directive.decode(out, "monitor_start") is not None

    @pytest.mark.asyncio
    async def test_agent_stop_then_an_update_says_to_arm_a_new_watch(
        self, bound: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reading = await self._reading(tmp_path, by_agent=True)
        monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

        out = control.monitor_update("monitor_update", {"target": PR_B})

        assert session_directive.decode(out, "monitor_update") is None
        assert "stopped its own monitor" in out and "monitor_watch" in out

    @pytest.mark.usefixtures("watches_part_off")
    @pytest.mark.asyncio
    async def test_user_stop_then_another_target_is_refused_naming_who_clears_it(
        self, bound: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reading = await self._reading(tmp_path, by_agent=False)
        monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

        out = self._watch(PR_B)

        assert session_directive.decode(out, "monitor_watch") is None
        assert "retained as evidence" in out
        assert "owner" in out and "Clear" in out
