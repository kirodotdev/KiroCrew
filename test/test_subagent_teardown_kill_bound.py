"""A sub-agent's finished answer survives a slow session teardown.

The teardown's kill half has its own bound, inside the terminal report's grace: the bound
ends the teardown's wait, never the kill, which runs on and still signals every handle. A
completion whose kill was never confirmed carries the finished answer while its record
reads failed, and an ordinary teardown delivers it clean.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import subagent_force_stop_audit_helpers
from subagent_continuable_helpers import _mock_sessions as _completing_sessions
from subagent_force_stop_audit_helpers import (
    _REFUSAL,
    _START_ID,
    _hanging_reset,
    _kill_path_stubs,
    _mock_ctx_builder,
    _session_with_pid,
)
from subagent_stop_reason_helpers import _single_turn

from kiro_crew import process_identity
from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.process_identity import process_handle_of
from kiro_crew.session_lifecycle import TornDown
from kiro_crew.slack.gateway import _compose_subagent_completion
from kiro_crew.subagent import SubagentManager
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

# The shared fixtures, bound here by name so pytest registers them for this module.
_kill_seam = subagent_force_stop_audit_helpers._kill_seam
_leads_its_own_group = subagent_force_stop_audit_helpers._leads_its_own_group
_no_tree_behind_the_leader = subagent_force_stop_audit_helpers._no_tree_behind_the_leader


_ANSWER = "THE WHOLE FINISHED ANSWER."


def _answering_run(on_done: Any) -> SubagentManager:
    """A manager whose provider streams a whole answer and a successful complete event.

    The run claims its completed ending (``_ending_claimed``) and writes its result
    whole, so only its teardown is left to decide how the record ends. ``on_done``
    reads the record AT THE MOMENT the completion is handed to the parent.
    """
    sessions = _completing_sessions()
    sessions._sessions = {}
    sessions.tearing_down = MagicMock(return_value=[])
    factory, _calls = _single_turn(STOP_REASON_END_TURN, chunks=(_ANSWER,))
    provider = sessions.get_or_create.return_value[0]
    provider.stream = MagicMock(side_effect=factory)
    return SubagentManager(
        sessions=sessions,
        ctx_builder=_mock_ctx_builder(),
        on_done=AsyncMock(side_effect=on_done),
        on_event=AsyncMock(),
        is_yolo=lambda: True,
    )


async def _drain_report_tasks(manager: SubagentManager) -> None:
    """Wait for every task the manager holds, including ones a finishing kill adds."""
    while manager._report_tasks:
        await await_until(
            asyncio.gather(*manager._report_tasks, return_exceptions=True),
            what="the kill and the report tasks finishing",
        )


def _kill_rows(mock_sel: MagicMock) -> list[dict[str, Any]]:
    """The ``run_finally_force_kill`` audit rows in order: the bound's, then the late kill's."""
    rows = [
        call.kwargs
        for call in mock_sel().log_tool_invocation.call_args_list
        if call.kwargs.get("tool_name") == "run_finally_force_kill"
    ]
    assert len(rows) == 2, f"expected the bound's row and the late kill's, saw {rows}"
    assert "late" not in rows[0]["metadata"] and rows[1]["metadata"].get("late") is True
    return rows


def test_the_teardowns_kill_bound_fits_inside_the_reports_grace() -> None:
    """The tree walk ahead of the reset plus the kill bound end before the report stops waiting."""
    import kiro_crew.subagent as subagent_module

    assert (
        process_identity.TREE_REFRESH_TIMEOUT + subagent_module._TEARDOWN_KILL_TIMEOUT
        < subagent_module._TEARDOWN_REPORT_GRACE
    )


@pytest.mark.usefixtures("healthy_host_memory")
class TestAFinishedAnswerOutlivesASlowTeardown:
    """A run that claimed its completed ending and then hangs in its teardown's reset and kill."""

    @pytest.mark.asyncio
    async def test_a_finished_answer_whose_kill_outlives_the_grace_still_reaches_the_parent(
        self,
    ) -> None:
        """The report's grace runs out with the kill undecided: failed record, whole answer.

        The fail-safe holds -- no ``delivered`` tombstone, and the kill's later
        decision joins the record -- and the completion the parent receives carries
        the finished answer, named complete, instead of only the kill error.
        """
        seen: list[Any] = []
        manager = _answering_run(
            lambda info: seen.append(_compose_subagent_completion(info, _flush_only=False))
        )
        _hanging_reset(manager)
        children, alive, start_id, sweep = _kill_path_stubs()
        kill_may_decide = asyncio.Event()
        real_signal = process_identity._signal_retained_group

        async def _held_signal(*args: Any, **kwargs: Any) -> Any:
            # The kill half outlasts the report's grace: it decides (the group
            # signal is refused) only once the test has seen the report published.
            await await_until(kill_may_decide, what="the test releasing the kill")
            return await real_signal(*args, **kwargs)

        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.mark_delivered") as delivered,
            patch("kiro_crew.subagent._RESET_TIMEOUT", 0.05),
            patch("kiro_crew.subagent._TEARDOWN_REPORT_GRACE", 0.05),
            children,
            alive,
            start_id,
            sweep,
            patch("kiro_crew.process_identity._signal_retained_group", _held_signal),
            patch("kiro_crew.platform_compat.kill_process_group", MagicMock(side_effect=_REFUSAL)),
        ):
            info = manager.spawn("answer, then hang in the reset and stall in the kill", keep=True)
            assert info is not None and not info.error
            run_task = manager._tasks[info.id]
            _session_with_pid(manager, f"subagent:{info.id}", 9916)
            try:
                await async_wait_until(lambda: seen, describe=lambda: f"error={info.error!r}")
            finally:
                kill_may_decide.set()
            await await_until(run_task, what="the run finishing")
            await await_until(
                asyncio.gather(*manager._report_tasks, return_exceptions=True),
                what="the report tasks finishing",
            )

        assert info._ending_claimed, "the run never claimed its completed ending"
        assert len(seen) == 1, f"the parent received {len(seen)} completions"
        report = seen[0]
        assert report.status == "failed"
        assert "kill failed: the teardown had not decided its kill" in report.detail
        assert _ANSWER in report.detail, f"the finished answer was dropped: {report.detail!r}"
        assert "only stopping its process was not confirmed" in report.detail
        delivered.assert_not_called()  # the survivor stays in orphan reconciliation
        assert info.outcome == "failed"
        assert "kill failed: ValueError: kill_process_group: refusing" in info.error

    @pytest.mark.asyncio
    async def test_a_kill_that_never_decides_is_bounded_inside_the_reports_grace(
        self,
    ) -> None:
        """The kill half has its own bound, so an ordinary teardown decides before the grace ends.

        The grace is pinned wide and the kill bound narrow: the record names the
        bounded kill, never the grace running out. A completed run keeps its answer
        and its delivered tombstone hands the survivor to the next start.
        """
        seen: list[Any] = []
        manager = _answering_run(
            lambda info: seen.append(
                (info.error, _compose_subagent_completion(info, _flush_only=False))
            )
        )
        _hanging_reset(manager)
        children, alive, start_id, sweep = _kill_path_stubs()
        kill_released = asyncio.Event()

        async def _wedged_signal(*_args: Any, **_kwargs: Any) -> Any:
            # A kill that never decides on its own; the bound ends only the wait.
            await await_until(kill_released, what="the test releasing the wedged kill")
            return None

        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel") as mock_sel,
            patch("kiro_crew.subagent.mark_delivered") as delivered,
            patch("kiro_crew.subagent.clear_leaked_process"),
            patch("kiro_crew.subagent._RESET_TIMEOUT", 0.05),
            patch("kiro_crew.subagent._TEARDOWN_REPORT_GRACE", 10.0),
            patch("kiro_crew.subagent._TEARDOWN_KILL_TIMEOUT", 0.05),
            children,
            alive,
            start_id,
            sweep,
            patch("kiro_crew.process_identity._signal_retained_group", _wedged_signal),
            patch("kiro_crew.platform_compat.kill_process_group", MagicMock(side_effect=_REFUSAL)),
        ):
            info = manager.spawn("answer, then hang in the reset and wedge in the kill", keep=True)
            assert info is not None and not info.error
            run_task = manager._tasks[info.id]
            _session_with_pid(manager, f"subagent:{info.id}", 9917)
            try:
                await await_until(run_task, what="the run's teardown deciding")
                await async_wait_until(lambda: seen, describe=lambda: f"error={info.error!r}")
            finally:
                kill_released.set()
            await _drain_report_tasks(manager)

        assert len(seen) == 1, f"the parent received {len(seen)} completions"
        error_at_delivery, report = seen[0]
        assert not error_at_delivery, f"the report outwaited the kill: {error_at_delivery!r}"
        assert report.status == "completed"
        assert _ANSWER in report.detail
        assert info.outcome == "completed"
        delivered.assert_called_once()
        assert delivered.call_args.kwargs["leaked_process"] is True
        bound_row, late_row = _kill_rows(mock_sel)
        assert bound_row["outcome"] == "failed"
        assert bound_row["error"] == "the kill had not decided 0s after the reset; not confirmed"
        assert late_row["outcome"] == "sigkill"

    @pytest.mark.asyncio
    async def test_the_kill_bound_ends_the_wait_not_the_kill(self) -> None:
        """Past its bound the kill runs on: every handle is signalled once the slow hop returns.

        The record names the kill not confirmed and the report publishes. A kill
        cancelled at the bound left the handle in flight, and every handle after
        it, running until the next start.
        """
        seen: list[Any] = []
        manager = _answering_run(lambda info: seen.append(info.error))
        _hanging_reset(manager)
        children, alive, start_id, sweep = _kill_path_stubs()
        hop_returns = asyncio.Event()
        real_signal = process_identity._signal_retained_group

        async def _slow_hop(*args: Any, **kwargs: Any) -> Any:
            # The executor hop returns only after the bound has ended the wait.
            await await_until(hop_returns, what="the test releasing the slow hop")
            return await real_signal(*args, **kwargs)

        successor = MagicMock()
        successor.provider._client._pid = 9929
        successor.provider._client._start_time = _START_ID
        successor.provider._client._child_pids = {}
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel") as mock_sel,
            patch("kiro_crew.subagent.mark_delivered"),
            patch("kiro_crew.subagent.clear_leaked_process") as cleared,
            patch("kiro_crew.subagent._RESET_TIMEOUT", 0.05),
            patch("kiro_crew.subagent._TEARDOWN_REPORT_GRACE", 10.0),
            patch("kiro_crew.subagent._TEARDOWN_KILL_TIMEOUT", 0.05),
            children,
            alive,
            start_id,
            sweep,
            patch("kiro_crew.process_identity._signal_retained_group", _slow_hop),
            patch("kiro_crew.platform_compat.kill_process_group") as group_kill,
        ):
            # Two processes under the key: a torn-down successor and the live session.
            manager._sessions.tearing_down.return_value = [
                TornDown(session=successor, handle=process_handle_of(successor))
            ]
            info = manager.spawn("answer, then hang in the reset and in the kill's hop", keep=True)
            assert info is not None and not info.error
            run_task = manager._tasks[info.id]
            _session_with_pid(manager, f"subagent:{info.id}", 9919)
            try:
                await await_until(run_task, what="the run's teardown deciding")
                await async_wait_until(lambda: seen, describe=lambda: f"error={info.error!r}")
                group_kill.assert_not_called()  # the hop is still held
            finally:
                hop_returns.set()
            await _drain_report_tasks(manager)

        killed = sorted(call.args[0] for call in group_kill.call_args_list)
        assert killed == [9919, 9929], f"the kill reached {killed} of the two processes"
        assert seen == [""] and info.outcome == "completed"  # published clean
        bound_row, late_row = _kill_rows(mock_sel)
        assert bound_row["error"] == "the kill had not decided 0s after the reset; not confirmed"
        # The kill ended both processes after its bound: the audit says so, and the
        # leak flag goes, in memory and on the delivered tombstone.
        assert late_row["outcome"] == "sigkill" and late_row["error"] == ""
        assert late_row["metadata"] == {"subagent_id": info.id, "late": True}
        assert info._leaked_process is False
        cleared.assert_called_once_with(info.id)

    @pytest.mark.asyncio
    async def test_a_kill_that_fails_after_its_bound_keeps_the_process_for_the_next_start(
        self,
    ) -> None:
        """A kill that fails past its bound writes its own failed row and keeps the leak flag."""
        seen: list[Any] = []
        manager = _answering_run(lambda info: seen.append(info.error))
        _hanging_reset(manager)
        children, alive, start_id, sweep = _kill_path_stubs()
        hop_returns = asyncio.Event()
        real_signal = process_identity._signal_retained_group

        async def _slow_hop(*args: Any, **kwargs: Any) -> Any:
            await await_until(hop_returns, what="the test releasing the slow hop")
            return await real_signal(*args, **kwargs)

        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel") as mock_sel,
            patch("kiro_crew.subagent.mark_delivered"),
            patch("kiro_crew.subagent.clear_leaked_process") as cleared,
            patch("kiro_crew.subagent._RESET_TIMEOUT", 0.05),
            patch("kiro_crew.subagent._TEARDOWN_REPORT_GRACE", 10.0),
            patch("kiro_crew.subagent._TEARDOWN_KILL_TIMEOUT", 0.05),
            children,
            alive,
            start_id,
            sweep,
            patch("kiro_crew.process_identity._signal_retained_group", _slow_hop),
            patch("kiro_crew.platform_compat.kill_process_group", MagicMock(side_effect=_REFUSAL)),
        ):
            info = manager.spawn("answer, then hang in the reset and fail the late kill", keep=True)
            assert info is not None and not info.error
            run_task = manager._tasks[info.id]
            _session_with_pid(manager, f"subagent:{info.id}", 9921)
            try:
                await await_until(run_task, what="the run's teardown deciding")
                await async_wait_until(lambda: seen, describe=lambda: f"error={info.error!r}")
            finally:
                hop_returns.set()
            await _drain_report_tasks(manager)

        bound_row, late_row = _kill_rows(mock_sel)
        assert bound_row["outcome"] == "failed"
        assert late_row["outcome"] == "failed"
        assert "kill_process_group: refusing" in late_row["error"]
        assert info._leaked_process is True
        cleared.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_finished_answer_whose_reset_ended_the_process_is_delivered_clean(
        self,
    ) -> None:
        """Control: an ordinary teardown of a claimed answer -- completed, clean, delivered."""
        seen: list[Any] = []
        manager = _answering_run(
            lambda info: seen.append(
                (info.error, _compose_subagent_completion(info, _flush_only=False))
            )
        )

        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel") as mock_sel,
            patch("kiro_crew.subagent.mark_delivered") as delivered,
            patch("kiro_crew.platform_compat.get_process_start_id", return_value=None),
            patch("kiro_crew.platform_compat.pid_exists", return_value=False),
            patch("kiro_crew.platform_compat.kill_process_group") as group_kill,
        ):
            info = manager.spawn("answer and end cleanly", keep=True)
            assert info is not None and not info.error
            _session_with_pid(manager, f"subagent:{info.id}", 9918)
            await await_until(manager._tasks[info.id], what="the run finishing")
            await await_until(
                asyncio.gather(*manager._report_tasks, return_exceptions=True),
                what="the report tasks finishing",
            )

        assert info._ending_claimed
        assert len(seen) == 1, f"the parent received {len(seen)} completions"
        error_at_delivery, report = seen[0]
        assert not error_at_delivery
        assert report.status == "completed"
        assert _ANSWER in report.detail and "not confirmed" not in report.detail
        group_kill.assert_not_called()
        delivered.assert_called_once_with(info.id, elapsed=info.elapsed, credits=info.credits)
        assert not [
            call
            for call in mock_sel().log_tool_invocation.call_args_list
            if call.kwargs.get("tool_name") == "run_finally_force_kill"
        ]
