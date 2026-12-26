"""A sub-agent conversation is never started again beside a process its kill may not have ended.

The teardown's kill can report a failure, or stop at its bound and run on. Recovery
waits for that kill up to the same bound and, when the process is still not
confirmed gone, finalizes the run as failed with the leak on its tombstone instead
of respawning. A continuation of such a run answers ``conversation_busy``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import subagent_force_stop_audit_helpers
from subagent_continuable_helpers import _manager as _continuable_manager
from subagent_continuable_helpers import _mock_sessions
from subagent_coverage_helpers import _info, _manager
from subagent_force_stop_audit_helpers import (
    _REFUSAL,
    _hanging_reset,
    _kill_path_stubs,
    _mock_ctx_builder,
    _overdue_run,
    _session_with_pid,
)

from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("close_subagent_managers")

# The shared fixtures, bound here by name so pytest registers them for this module.
_kill_seam = subagent_force_stop_audit_helpers._kill_seam
_leads_its_own_group = subagent_force_stop_audit_helpers._leads_its_own_group
_no_tree_behind_the_leader = subagent_force_stop_audit_helpers._no_tree_behind_the_leader


def _finished_kill(failure: str | None) -> asyncio.Future[tuple[str | None, bool]]:
    kill: asyncio.Future[tuple[str | None, bool]] = asyncio.get_running_loop().create_future()
    kill.set_result((failure, True))
    return kill


async def _recover(manager: SubagentManager, info: SubagentInfo) -> None:
    """Schedule recovery from a first attempt's task that ends at once, and await it."""

    async def _first_attempt() -> None:
        manager._schedule_cancel_recovery(info)

    await asyncio.create_task(_first_attempt())
    await await_until(manager._tasks[f"{info.id}:recovery"], what="the recovery task")


def _recovering_run(**fields: object) -> tuple[SubagentManager, SubagentInfo]:
    manager = _manager()
    info = _info("r1", _pid=4242, **fields)
    info.started = 1.0
    info._recovering = True
    manager._agents[info.id] = info
    return manager, info


class TestProcessStopUnconfirmed:
    def test_a_kill_that_confirmed_inside_its_bound_leaves_nothing_unconfirmed(self) -> None:
        assert _info().process_stop_unconfirmed is False

    def test_a_kill_that_failed_inside_its_bound_is_unconfirmed(self) -> None:
        info = _info(_kill_unconfirmed=True)
        assert info.process_stop_unconfirmed is True

    @pytest.mark.asyncio
    async def test_a_late_kill_is_judged_by_its_own_ending(self) -> None:
        pending = asyncio.get_running_loop().create_future()
        assert _info(_kill_unconfirmed=True, _late_kill=pending).process_stop_unconfirmed
        ended = _finished_kill(None)
        assert not _info(_kill_unconfirmed=True, _late_kill=ended).process_stop_unconfirmed
        failed = _finished_kill("kill failed: refused")
        assert _info(_kill_unconfirmed=True, _late_kill=failed).process_stop_unconfirmed


class TestRecoveryBesideAnUnendedProcess:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("late", ["none", "failed"], ids=["failed in bound", "failed late"])
    async def test_recovery_finalizes_instead_of_respawning(self, late: str) -> None:
        """The first attempt's process may still run: no second process, the leak recorded."""
        kill = _finished_kill("kill failed: refused") if late == "failed" else None
        manager, info = _recovering_run(_kill_unconfirmed=True, _late_kill=kill)
        with (
            patch.object(manager, "_run", new=AsyncMock()) as respawn,
            patch.object(manager, "_run_terminal_report", new=AsyncMock()) as report,
            patch.object(manager, "_write_tombstone") as tombstone,
            patch.object(manager, "_record_cost"),
            patch("kiro_crew.subagent.Stats"),
        ):
            await _recover(manager, info)

        respawn.assert_not_called()
        report.assert_awaited_once()
        assert info.done and info.outcome == "failed"
        assert "was not started again beside it" in info.error
        tombstone.assert_called_once_with(info, "cancelled")
        assert info._pid == 4242  # the first attempt's process, for the next start to end

    @pytest.mark.asyncio
    async def test_recovery_waits_for_a_late_kill_and_respawns_once_it_ends(self) -> None:
        """A kill still running at the bound ends during the wait: the respawn goes ahead."""
        kill: asyncio.Future[tuple[str | None, bool]] = asyncio.get_running_loop().create_future()
        manager, info = _recovering_run(_kill_unconfirmed=True, _late_kill=kill)
        asyncio.get_running_loop().call_soon(kill.set_result, (None, True))
        with (
            patch.object(manager, "_run", new=AsyncMock()) as respawn,
            patch.object(manager, "_fire_event", new=AsyncMock()),
        ):
            await _recover(manager, info)
            await await_until(manager._tasks[info.id], what="the respawned run")

        respawn.assert_awaited_once_with(info)
        assert not info.done and not info.error
        # The first attempt's kill is forgotten: the replacement's own failed kill,
        # inside its bound, must read unconfirmed rather than as kill1's success.
        assert info._late_kill is None and not info._kill_unconfirmed
        info._kill_unconfirmed = True
        assert info.process_stop_unconfirmed

    @pytest.mark.asyncio
    async def test_a_kill_that_never_decides_is_waited_out_only_up_to_its_bound(self) -> None:
        kill: asyncio.Future[tuple[str | None, bool]] = asyncio.get_running_loop().create_future()
        manager, info = _recovering_run(_kill_unconfirmed=True, _late_kill=kill)
        with (
            patch.object(manager, "_run", new=AsyncMock()) as respawn,
            patch.object(manager, "_run_terminal_report", new=AsyncMock()),
            patch.object(manager, "_write_tombstone") as tombstone,
            patch.object(manager, "_record_cost"),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent._TEARDOWN_KILL_TIMEOUT", 0.05),
        ):
            await _recover(manager, info)

        respawn.assert_not_called()
        assert not kill.done(), "the wait must not cancel the kill it waited on"
        tombstone.assert_called_once_with(info, "cancelled")
        kill.cancel()


@pytest.mark.usefixtures("healthy_host_memory")
@pytest.mark.asyncio
async def test_an_unexpected_cancel_whose_kill_fails_is_not_rerun_beside_the_process() -> None:
    """End to end: the teardown's kill is refused, so recovery starts no second process."""
    sessions = _mock_sessions()
    sessions._sessions = {}
    sessions.tearing_down = MagicMock(return_value=[])
    provider = sessions.get_or_create.return_value[0]
    streaming = asyncio.Event()

    async def _first_turn_hangs(*_args: object, **_kwargs: object):  # type: ignore[no-untyped-def]
        streaming.set()
        await asyncio.Event().wait()
        yield  # noqa: unreachable -- makes this an async generator

    async def _later_turns(*_args: object, **_kwargs: object):  # type: ignore[no-untyped-def]
        return
        yield  # noqa: unreachable -- makes this an async generator

    turns = iter([_first_turn_hangs, _later_turns, _later_turns])
    provider.stream = MagicMock(side_effect=lambda *a, **kw: next(turns)(*a, **kw))
    manager = SubagentManager(
        sessions=sessions,
        ctx_builder=_mock_ctx_builder(),
        on_done=AsyncMock(),
        on_event=AsyncMock(),
        is_yolo=lambda: True,
    )
    _hanging_reset(manager)
    children, alive, start_id, sweep = _kill_path_stubs()
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.mark_delivered"),
        patch("kiro_crew.subagent._RESET_TIMEOUT", 0.05),
        children,
        alive,
        start_id,
        sweep,
        patch("kiro_crew.platform_compat.kill_process_group", MagicMock(side_effect=_REFUSAL)),
    ):
        info = manager.spawn("hang in the first turn", keep=True)
        assert info is not None and not info.error
        _session_with_pid(manager, f"subagent:{info.id}", 9931)
        await await_until(streaming, what="the first turn streaming")
        manager._tasks[info.id].cancel()  # from outside the manager: recoverable
        await async_wait_until(lambda: info.done, describe=lambda: f"error={info.error!r}")
        await await_until(
            asyncio.gather(*manager._report_tasks, return_exceptions=True),
            what="the report tasks finishing",
        )

    assert provider.stream.call_count == 1, "recovery started a second process beside the first"
    assert info.outcome == "failed"
    assert "was not started again beside it" in info.error


def test_any_tombstone_of_a_run_whose_stop_is_unconfirmed_carries_the_leak() -> None:
    """Whichever arm writes it, the record hands the process to the next start."""
    from kiro_crew.subagent import create_agent_folder, read_tombstone

    manager = _manager()
    info = _info("leaky1", _kill_unconfirmed=True, _pid=4243)
    info.started = 1.0
    create_agent_folder(info.id, memory_mode="persistent")

    manager._write_tombstone(info, "error")

    tombstone = read_tombstone(info.id)
    assert tombstone is not None and tombstone.get("leaked_process") is True
    assert tombstone.get("pid") == 4243


class TestContinuationBesideAnUnendedProcess:
    def test_a_finished_run_whose_stop_is_unconfirmed_holds_its_conversation(self) -> None:
        manager = _continuable_manager()
        finished = SubagentInfo(id="orig1234", task="t", done=True, _kill_unconfirmed=True)
        manager._agents["orig1234"] = finished
        with patch("kiro_crew.subagent.sel"), patch.object(manager, "spawn") as spawn:
            info = manager.continue_conversation("orig1234", "more work")

        spawn.assert_not_called()
        assert info is not None and info.done
        assert info.error.startswith(
            "conversation_busy: run orig1234's process was not confirmed stopped"
        )

    @pytest.mark.asyncio
    async def test_a_finished_continuation_with_an_unconfirmed_stop_holds_its_owner(
        self,
    ) -> None:
        manager = _continuable_manager()
        kill: asyncio.Future[tuple[str | None, bool]] = asyncio.get_running_loop().create_future()
        finished = SubagentInfo(
            id="continued1",
            task="first follow-up",
            done=True,
            conversation_key="subagent:original1",
            app="",
            _kill_unconfirmed=True,
            _late_kill=kill,
        )
        manager._agents[finished.id] = finished
        asyncio.get_running_loop().call_soon(kill.set_result, ("kill failed: refused", True))
        with patch("kiro_crew.subagent.sel"), patch.object(manager, "spawn_async") as spawn:
            info = await manager._continuation.continue_conversation_async_impl(
                finished.id, "second follow-up"
            )

        assert kill.done(), "the continuation must wait for the kill on its owner's conversation"
        spawn.assert_not_called()
        assert info is not None and info.done
        assert info.error.startswith(
            "conversation_busy: run continued1's process was not confirmed stopped"
        )

    def test_a_confirmed_finished_continuation_ignores_another_live_owner_run(self) -> None:
        manager = _continuable_manager()
        finished = SubagentInfo(
            id="continued1",
            task="first follow-up",
            done=True,
            conversation_key="subagent:original1",
            app="",
        )
        manager._agents[finished.id] = finished
        manager._agents["other1"] = SubagentInfo(
            id="other1",
            task="other work",
            conversation_key="subagent:original1",
        )
        started = SubagentInfo(id="continued2", task="second follow-up")
        with (
            patch("kiro_crew.subagent.sel"),
            patch.object(manager, "_inherited_memory_store", return_value="global"),
            patch.object(manager, "_inherited_context_groups", return_value=(True, True, True)),
            patch.object(manager, "_promote_conversation"),
            patch.object(manager, "spawn", return_value=started) as spawn,
        ):
            info = manager.continue_conversation(finished.id, "second follow-up")

        assert info is started
        assert spawn.call_args.kwargs["conversation_key"] == "subagent:continued1"

    def test_a_finished_run_whose_kill_confirmed_does_not_hold_it(self) -> None:
        manager = _continuable_manager()
        manager._agents["orig1234"] = SubagentInfo(id="orig1234", task="t", done=True)
        assert manager._conversation_busy("subagent:orig1234") is None

    @pytest.mark.asyncio
    async def test_a_continuation_waits_for_a_late_kill_before_judging(self) -> None:
        manager = _continuable_manager()
        kill: asyncio.Future[tuple[str | None, bool]] = asyncio.get_running_loop().create_future()
        manager._agents["orig1234"] = SubagentInfo(
            id="orig1234", task="t", done=True, _kill_unconfirmed=True, _late_kill=kill
        )
        asyncio.get_running_loop().call_soon(kill.set_result, (None, True))

        await manager._continuation._await_late_kill("subagent:orig1234")

        assert kill.done()
        assert manager._conversation_busy("subagent:orig1234") is None


async def _stop_through(manager: SubagentManager, info: SubagentInfo, stopper: str) -> None:
    """End the run the way ``stopper`` does: a user Stop, or the reaper's deadline."""
    if stopper == "stop":
        assert await manager.cancel(info.id)
    else:
        await manager._force_reap(info.id, info, 7200.0)


def _assert_continuation_refused(manager: SubagentManager, info: SubagentInfo) -> None:
    with patch("kiro_crew.subagent.sel"), patch.object(manager, "spawn") as spawn:
        follow_up = manager.continue_conversation(info.id, "more work")

    spawn.assert_not_called()
    assert follow_up is not None and follow_up.done
    assert follow_up.error.startswith(
        f"conversation_busy: run {info.id}'s process was not confirmed stopped"
    )


class TestAReapWhoseKillFailsHoldsTheConversation:
    """A Stop, a deadline reap and a shutdown-cancelled reap all end the run through the reap.

    Its kill can be refused or cut short; the run is then marked unconfirmed, so a
    continuation is refused rather than started beside the process that may still run.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stopper", ["stop", "deadline"])
    async def test_a_refused_kill_refuses_the_continuation(self, stopper: str) -> None:
        manager, info, session_key = _overdue_run(f"{stopper}fail1", pid=6060)
        manager._sessions.reset = AsyncMock(return_value=True)
        children, alive, start_id, sweep = _kill_path_stubs()
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            children,
            alive,
            start_id,
            sweep,
            patch("kiro_crew.platform_compat.kill_process_group", MagicMock(side_effect=_REFUSAL)),
        ):
            await _stop_through(manager, info, stopper)

        assert info.done and "kill failed" in info.error
        assert info.process_stop_unconfirmed
        assert manager._conversation_busy(session_key) is info
        _assert_continuation_refused(manager, info)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stopper", ["stop", "deadline"])
    async def test_a_confirmed_kill_leaves_the_conversation_free(self, stopper: str) -> None:
        manager, info, session_key = _overdue_run(f"{stopper}ok1", pid=6161)
        manager._sessions.reset = AsyncMock(return_value=True)
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.platform_compat.get_process_start_id", return_value=None),
            patch("kiro_crew.platform_compat.pid_exists", return_value=False),
        ):
            await _stop_through(manager, info, stopper)

        assert info.done and "kill failed" not in (info.error or "")
        assert not info.process_stop_unconfirmed
        assert manager._conversation_busy(session_key) is None

    @pytest.mark.asyncio
    async def test_a_reap_cancelled_before_its_kill_decided_refuses_the_continuation(
        self,
    ) -> None:
        """A shutdown cancels the reap inside its hanging reset: the kill never decided."""
        manager, info, session_key = _overdue_run("shutfail1", pid=6262)
        entered = _hanging_reset(manager)
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            reap = asyncio.create_task(manager._force_reap(info.id, info, 7200.0))
            await await_until(entered, what="the reap parked in its reset")
            reap.cancel()
            with pytest.raises(asyncio.CancelledError):
                await await_until(reap, what="the cancelled reap")
            await await_until(
                asyncio.gather(*manager._report_tasks, return_exceptions=True),
                what="the report tasks finishing",
            )

        assert info.done and "the stop was cancelled before its kill decided" in info.error
        assert info.process_stop_unconfirmed
        assert manager._conversation_busy(session_key) is info
        _assert_continuation_refused(manager, info)
