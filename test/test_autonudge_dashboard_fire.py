"""Tests for the dashboard auto-nudge fire path.

A slot missing from the in-memory registry is not a dead session: the registry is empty
for a tab navigated away from, and for EVERY slot right after a restart, because
``AutoNudgeService.start()`` re-arms timers before slots are restored. So the fire path
rehydrates from persisted history and respects only a tab the user explicitly closed,
the same contract as the cron origin-injection path.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.autonudge import NudgeLoop
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.monitoring.completion import MonitorCompletionHook
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import await_until


def _loop(slot_key: str = "chat-1-1785") -> NudgeLoop:
    return NudgeLoop(
        id="loop-abc",
        slot_key=slot_key,
        message="check the PR",
        idle_secs=300,
        max_cycles=24,
        cycle_count=3,
    )


def _structured_loop() -> NudgeLoop:
    """A loop whose structured monitor has an actionable wake in flight."""
    loop = _loop()
    loop.monitor = MonitorState(
        kind="github_pull_request",
        target="owner/repo#123",
        objective="review_ready",
        created_ts=1_000.0,
        last_wake_fingerprint="failure-a",
        wake_in_flight=True,
    )
    return loop


def _slot(key: str = "chat-1-1785", *, running: bool = False) -> MagicMock:
    slot = MagicMock()
    slot.key = key
    slot.running = running
    slot._queue = []
    slot.is_closing = False
    slot.mode = ""
    slot.memory_mode = "persistent"
    # Real _ChatSlot defaults this False; a bare MagicMock would return a truthy
    # Mock and trip the structural-terminal guard, so model the default here.
    slot._last_turn_structural_terminal = False
    slot._last_turn_structural_terminal_loop_id = ""
    slot._last_turn_structural_terminal_loop_gen = 0
    return slot


def _orchestrator() -> gw.GatewayOrchestrator:
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.dashboard_state = SimpleNamespace(
        get_slot=MagicMock(return_value=None),
        push_slots_update=MagicMock(),
        _background_tasks=set(),
        # FIX 2 seam: the real method awaits the turn under the unattended-turn
        # semaphore. Here it is a plain passthrough returning the inner
        # coroutine, so ``_fake_spawn`` can still close exactly one coroutine.
        run_background_turn=MagicMock(side_effect=lambda _slot, coro: coro),
    )
    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.remove = AsyncMock()
    orch.autonudge_svc.monitor_dispatch_is_authorized = AsyncMock(return_value=True)
    orch._session_tasks = {}
    return orch


def _fake_spawn():
    """Stand-in for ``spawn_guarded_turn`` that does not run the turn.

    Closes the coroutine it is handed so the test never leaks a pending
    coroutine (which would surface as a RuntimeWarning rather than a failure).
    """
    calls: list[object] = []

    def _spawn(state, slot, coro, **kwargs):
        coro.close()
        calls.append(slot)
        return MagicMock(name="turn-task")

    _spawn.calls = calls  # type: ignore[attr-defined]
    return _spawn


async def _settle(*tasks: asyncio.Task) -> None:
    """Cancel what still runs, then wait for every task to end under a lost-run bound."""
    for task in tasks:
        if not task.done():
            task.cancel()
    await await_until(asyncio.gather(*tasks, return_exceptions=True), what="the test's tasks")


async def _run_chat_through_monitor_boundary(*_args, **kwargs) -> None:
    """Model the runner's final structured-claim gate for gateway unit tests."""
    hook = kwargs.get("monitor_completion")
    if hook is None or not await hook.authorize():
        return
    hook.mark_accepted()


class TestDashboardNudgeSlotResolution:
    @pytest.mark.asyncio
    async def test_cold_slot_is_rehydrated_and_the_turn_runs(self) -> None:
        """The headline fix: a loop must survive a closed browser tab / restart."""
        orch = _orchestrator()
        loop = _loop()
        restored = _slot()
        spawn = _fake_spawn()
        with (
            patch.object(
                gw,
                "rehydrate_slot_from_history_async",
                new=AsyncMock(return_value=restored),
            ) as rehydrate,
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(loop) is True
        rehydrate.assert_awaited_once_with(orch.dashboard_state, loop.slot_key, adopt_closed=True)
        orch.autonudge_svc.remove.assert_not_awaited()
        assert spawn.calls == [restored], "the nudge turn did not run in the restored slot"
        assert orch._session_tasks[restored.key] is restored.task

    @pytest.mark.asyncio
    async def test_rehydration_uses_the_loop_affine_async_form(self) -> None:
        """Reads go off-loop; slot construction must stay ON the loop.

        Slot construction broadcasts through ``asyncio.Queue.put_nowait`` /
        ``Event.set`` and ``ensure_future``, none thread-safe; off-loop the error marks
        every connected dashboard client dead.
        """
        orch = _orchestrator()
        loop = _loop()
        restored = _slot()
        spawn = _fake_spawn()
        with (
            patch.object(
                gw, "rehydrate_slot_from_history_async", new=AsyncMock(return_value=restored)
            ) as rehydrate,
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(loop) is True
        rehydrate.assert_awaited_once_with(orch.dashboard_state, loop.slot_key, adopt_closed=True)
        assert spawn.calls == [restored]

    @pytest.mark.asyncio
    async def test_fire_does_not_touch_the_startup_restore_flag(self) -> None:
        """``restoring_open_slots`` is owned by the startup restore.

        A nudge fire that set and then unconditionally cleared it could clear it
        mid-restore — re-enabling the periodic flush and letting a partial slot
        snapshot be persisted, which loses open tabs. The flag only existed to
        fence the thread hop, so it goes with the hop.
        """
        orch = _orchestrator()
        orch.dashboard_state.restoring_open_slots = True  # pretend a restore is running
        with (
            patch.object(
                gw, "rehydrate_slot_from_history_async", new=AsyncMock(return_value=_slot())
            ),
            patch.object(gw, "spawn_guarded_turn", _fake_spawn()),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            await orch._fire_dashboard_nudge(_loop())
        assert (
            orch.dashboard_state.restoring_open_slots is True
        ), "the nudge fire cleared a flag the startup restore owns"

    @pytest.mark.asyncio
    async def test_hot_slot_skips_rehydration(self) -> None:
        """get_slot stays the fast path; rehydration is only the miss fallback."""
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "rehydrate_slot_from_history_async", new=AsyncMock()) as rehydrate,
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(_loop()) is True
        rehydrate.assert_not_awaited()
        assert spawn.calls == [live]

    @pytest.mark.asyncio
    async def test_structured_monitor_passes_completion_hook_only_to_its_turn(self) -> None:
        """A dashboard action reports raw completion without changing legacy turns."""
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        run_chat = AsyncMock(side_effect=_run_chat_through_monitor_boundary)
        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=run_chat),
        ):
            assert await orch._fire_dashboard_nudge(structured) is True
            assert await orch._fire_dashboard_nudge(_loop()) is True
            await asyncio.gather(*spawned)

        first, second = run_chat.call_args_list
        assert isinstance(first.kwargs["monitor_completion"], MonitorCompletionHook)
        assert first.kwargs["_prompt_depth"] == 1
        assert "monitor_completion" not in second.kwargs
        assert "_prompt_depth" not in second.kwargs

    @pytest.mark.asyncio
    async def test_queued_monitor_rechecks_claim_after_background_permit(self) -> None:
        orch = _orchestrator()
        live = _slot()
        live.unattended = True
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        queued = asyncio.Event()
        permit = asyncio.Event()

        async def _run_after_permit(_slot, coro):
            queued.set()
            await permit.wait()
            return await coro

        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        orch.dashboard_state.run_background_turn = _run_after_permit
        run_chat = AsyncMock(side_effect=_run_chat_through_monitor_boundary)

        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=run_chat),
        ):
            fire = asyncio.create_task(orch._fire_dashboard_nudge(structured, "[Monitor wake]"))
            await queued.wait()
            assert not fire.done()
            orch.autonudge_svc.monitor_dispatch_is_authorized.assert_not_awaited()
            live.append.assert_not_called()
            orch.autonudge_svc.monitor_dispatch_is_authorized.return_value = False
            permit.set()
            result = await fire
            await spawned[0]

        assert result is gw.MonitorDispatchResult.UNAVAILABLE
        orch.autonudge_svc.monitor_dispatch_is_authorized.assert_awaited_once_with(
            structured.id, "failure-a"
        )
        live.append.assert_not_called()
        run_chat.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_monitor_stop_during_runner_setup_returns_unavailable(self) -> None:
        """Dashboard dispatch is not accepted until the runner reaches provider entry."""
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        setup_entered = asyncio.Event()
        finish_setup = asyncio.Event()

        async def _run_chat_at_real_boundary(*_args, **kwargs):
            setup_entered.set()
            await finish_setup.wait()
            hook = kwargs["monitor_completion"]
            if not await hook.authorize():
                return
            hook.mark_accepted()

        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        orch.autonudge_svc.monitor_dispatch_is_authorized.return_value = True
        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_run_chat_at_real_boundary),
        ):
            fire = asyncio.create_task(orch._fire_dashboard_nudge(structured, "[Monitor wake]"))
            await setup_entered.wait()
            orch.autonudge_svc.monitor_dispatch_is_authorized.return_value = False
            finish_setup.set()
            result = await fire
            await spawned[0]

        assert result is gw.MonitorDispatchResult.UNAVAILABLE

    @pytest.mark.asyncio
    async def test_monitor_stop_during_rehydration_never_spawns_as_ordinary(self) -> None:
        """A revoked structured claim cannot lose its hook and enter the legacy path."""
        orch = _orchestrator()
        live = _slot()
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        spawn = _fake_spawn()

        async def _stop_during_rehydration(*_args, **_kwargs):
            assert structured.monitor is not None
            structured.monitor.wake_in_flight = False
            return live

        with (
            patch.object(
                gw,
                "rehydrate_slot_from_history_async",
                new=_stop_during_rehydration,
            ),
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            result = await orch._fire_dashboard_nudge(structured, "[Monitor wake]")

        assert result is gw.MonitorDispatchResult.UNAVAILABLE
        live.append.assert_not_called()
        assert spawn.calls == []

    @pytest.mark.asyncio
    async def test_monitor_shutdown_refusal_returns_busy_without_appending(self) -> None:
        """Admission remains pending until the runner crosses the shutdown gate."""
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        spawned: list[asyncio.Task] = []

        async def _run_chat_refused_by_shutdown(*_args, **kwargs):
            hook = kwargs["monitor_completion"]
            assert await hook.authorize()
            # SessionManager.begin_turn refuses before mark_accepted.

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_run_chat_refused_by_shutdown),
        ):
            result = await orch._fire_dashboard_nudge(structured, "[Monitor wake]")
            await spawned[0]

        assert result is gw.MonitorDispatchResult.BUSY
        live.append.assert_not_called()

    @pytest.mark.asyncio
    async def test_monitor_rechecks_dashboard_mode_before_provider_entry(self) -> None:
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        spawned: list[asyncio.Task] = []

        async def _switch_mode_before_authorization(*_args, **kwargs):
            live.mode = "crew"
            assert not await kwargs["monitor_completion"].authorize()

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch(
                "kiro_crew.dashboard.chat._run_chat",
                new=_switch_mode_before_authorization,
            ),
        ):
            result = await orch._fire_dashboard_nudge(structured, "[Monitor wake]")
            await spawned[0]

        assert result is gw.MonitorDispatchResult.UNAVAILABLE
        orch.autonudge_svc.monitor_dispatch_is_authorized.assert_awaited_once_with(
            structured.id, "failure-a"
        )
        live.append.assert_not_called()

    @pytest.mark.asyncio
    async def test_monitor_reports_busy_when_background_admission_times_out(self) -> None:
        orch = _orchestrator()
        live = _slot()
        live.unattended = True
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )

        async def _reject_at_capacity(_slot, coro):
            coro.close()
            raise TimeoutError("background queue remained full")

        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        orch.dashboard_state.run_background_turn = _reject_at_capacity
        run_chat = AsyncMock()

        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=run_chat),
        ):
            result = await orch._fire_dashboard_nudge(structured, "[Monitor wake]")
            await spawned[0]

        assert result is gw.MonitorDispatchResult.BUSY
        orch.autonudge_svc.monitor_dispatch_is_authorized.assert_not_awaited()
        live.append.assert_not_called()
        run_chat.assert_not_called()

    @pytest.mark.asyncio
    async def test_monitor_wake_frame_names_the_wake_before_its_row_lands(self) -> None:
        """The frame that first shows the slot running already says it is a wake.

        The ``nudge`` row is written only once the runner accepts the turn, so earlier
        frames would read as a turn the user started on the Crewmates page.
        """
        orch = _orchestrator()
        live = _ChatSlot("chat-1-1785")
        live.append("user", "how is it going?")
        live.append("assistant", "Round 3 is in review.")
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        # Each push: the frame, and the transcript roles at that moment.
        frames: list[tuple[dict, list[str]]] = []
        orch.dashboard_state.push_slots_update = MagicMock(
            side_effect=lambda: frames.append((live.to_dict(), [m["role"] for m in live.messages]))
        )
        setup_entered = asyncio.Event()
        finish_setup = asyncio.Event()

        async def _run_chat_at_real_boundary(*_args, **kwargs):
            setup_entered.set()
            await await_until(finish_setup, what="the test releasing the runner's setup")
            hook = kwargs["monitor_completion"]
            if not await hook.authorize():
                return
            hook.mark_accepted()

        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_run_chat_at_real_boundary),
        ):
            fire = asyncio.create_task(
                orch._fire_dashboard_nudge(_structured_loop(), "[Monitor wake]")
            )
            try:
                await await_until(setup_entered, what="the wake's runner setup")
                assert [m["role"] for m in live.messages] == ["user", "assistant"]
                assert frames and frames[0][0]["running"] is True
                assert frames[0][0].get("wake_starting") is True
                finish_setup.set()
                result = await await_until(fire, what="the wake's admission")
                await await_until(spawned[0], what="the wake's turn")
            finally:
                finish_setup.set()
                await _settle(fire, *spawned)

        assert result is gw.MonitorDispatchResult.DISPATCHED
        assert [m["role"] for m in live.messages] == ["user", "assistant", "nudge"]
        # Every frame that shows the slot running names the wake: by the flag
        # until the row is written, by the row after.
        for payload, roles in frames:
            assert not payload["running"] or payload.get("wake_starting") or "nudge" in roles
        assert frames[-1][0]["wake_starting"] is False
        assert live.to_dict()["wake_starting"] is False

    @pytest.mark.asyncio
    async def test_refused_monitor_wake_leaves_no_starting_mark(self) -> None:
        """A wake the runner never accepts writes no row and leaves no mark."""
        orch = _orchestrator()
        live = _ChatSlot("chat-1-1785")
        orch.dashboard_state.get_slot = MagicMock(return_value=live)

        async def _reject_at_capacity(_slot, coro):
            coro.close()
            raise TimeoutError("background queue remained full")

        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        orch.dashboard_state.run_background_turn = _reject_at_capacity
        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            fire = asyncio.create_task(
                orch._fire_dashboard_nudge(_structured_loop(), "[Monitor wake]")
            )
            try:
                result = await await_until(fire, what="the refused wake's fire")
                await await_until(spawned[0], what="the refused wake's turn")
            finally:
                await _settle(fire, *spawned)

        assert result is gw.MonitorDispatchResult.BUSY
        assert live.messages == []
        payload = live.to_dict()
        assert payload["running"] is False
        assert payload.get("wake_starting") is False

    @pytest.mark.asyncio
    async def test_unreachable_session_retires_the_loop_once_with_a_reason(self, caplog) -> None:
        """A genuinely gone session (no history, or deleted) still retires.

        A tab the user dismissed with ✕ is retired by the close handler itself
        now (api_chat_slot_delete removes the loop), not by this miss — the fire
        path adopts a ``closed`` session so idle archival cannot destroy a loop.
        """
        orch = _orchestrator()
        loop = _loop()
        spawn = _fake_spawn()
        with (
            patch.object(gw, "rehydrate_slot_from_history_async", new=AsyncMock(return_value=None)),
            patch.object(gw, "spawn_guarded_turn", spawn),
            caplog.at_level(logging.WARNING, logger=gw.logger.name),
        ):
            assert await orch._fire_dashboard_nudge(loop) is False
        orch.autonudge_svc.remove.assert_awaited_once_with(
            loop.id, stop_reason="session_unreachable"
        )
        assert spawn.calls == []
        assert loop.slot_key in caplog.text
        assert "unreachable" in caplog.text

    @pytest.mark.asyncio
    async def test_running_slot_skips_without_retiring_the_loop(self) -> None:
        """A turn in flight defers the cycle; it must not count or destroy."""
        orch = _orchestrator()
        loop = _loop()
        before = loop.cycle_count
        orch.dashboard_state.get_slot = MagicMock(return_value=_slot(running=True))
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(loop) is False
        orch.autonudge_svc.remove.assert_not_awaited()
        assert spawn.calls == []
        assert loop.cycle_count == before

    @pytest.mark.asyncio
    async def test_dashboard_not_ready_skips_without_retiring_the_loop(self) -> None:
        """_init_autonudge can run before the dashboard exists, or with none."""
        orch = _orchestrator()
        orch.dashboard_state = None
        assert await orch._fire_dashboard_nudge(_loop()) is False
        orch.autonudge_svc.remove.assert_not_awaited()


class TestStructuralTerminalGuard:
    """A message loop must STOP once its delivered turn is rejected as malformed.

    A SHAPE rejection ("Improperly formed request") is deterministic, and
    ``_fire_dashboard_nudge`` returns True for any dispatched turn. The fire path reads
    ``_last_turn_structural_terminal`` and stops with the REPLACEABLE
    ``structural_terminal`` reason.
    """

    @pytest.mark.asyncio
    async def test_structural_terminal_last_turn_stops_the_loop_without_firing(self) -> None:
        orch = _orchestrator()
        loop = _loop()
        before = loop.cycle_count
        # The fence stops the loop: update returns it inactive.
        stopped = _loop()
        stopped.active = False
        orch.autonudge_svc.update = AsyncMock(return_value=stopped)
        slot = _slot()
        slot._last_turn_structural_terminal = True
        slot._last_turn_structural_terminal_loop_id = loop.id
        slot._last_turn_structural_terminal_loop_gen = loop.config_generation
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            # bool path (message loop) → False: nothing dispatched.
            assert await orch._fire_dashboard_nudge(loop) is False
        # The loop was stopped via the atomic (id, generation) fence, not removed.
        orch.autonudge_svc.update.assert_awaited_once_with(
            loop.id,
            active=False,
            stopped_reason=gw.STRUCTURAL_TERMINAL_REASON,
            expected_generation=loop.config_generation,
        )
        orch.autonudge_svc.remove.assert_not_awaited()
        assert spawn.calls == [], "a doomed malformed context was re-fired"
        assert loop.cycle_count == before

    @pytest.mark.asyncio
    async def test_quiescing_loop_none_verdict_is_not_dispatched(self) -> None:
        """update() returns None when the loop is quiescing/removed under
        maintenance (``_acquire_mutation_lock`` returns None), NOT only when the
        generation fence refuses. None must be treated as 'not a live target' --
        return without dispatching -- exactly like the sibling
        ``_stop_message_loop_if_structural_terminal`` seam, rather than falling
        through and re-firing the doomed context on a loop being torn down.
        """
        orch = _orchestrator()
        loop = _loop()
        before = loop.cycle_count
        # The mutation was refused because the loop is quiescing: update -> None.
        orch.autonudge_svc.update = AsyncMock(return_value=None)
        slot = _slot()
        slot._last_turn_structural_terminal = True
        slot._last_turn_structural_terminal_loop_id = loop.id
        slot._last_turn_structural_terminal_loop_gen = loop.config_generation
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            # bool path (message loop) -> False: nothing dispatched.
            assert await orch._fire_dashboard_nudge(loop) is False
        assert spawn.calls == [], "a quiescing loop was wrongly dispatched"
        assert loop.cycle_count == before

    @pytest.mark.asyncio
    async def test_stale_verdict_from_a_different_loop_does_not_stop_this_one(self) -> None:
        """The verdict is loop-scoped: a stale flag left by a STOPPED malformed
        loop must not deactivate a DIFFERENT loop armed later on the same slot.

        Scenario: a malformed loop was stopped (its id is recorded with the slot
        flag); the user then arms a NEW prompt loop on the same slot. The new
        loop's first fire must NOT be stopped by the old loop's verdict.
        """
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        slot = _slot()
        slot._last_turn_structural_terminal = True
        slot._last_turn_structural_terminal_loop_id = "old-malformed-loop"
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        new_loop = _loop()  # id "loop-abc" != "old-malformed-loop"
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(new_loop) is True
        orch.autonudge_svc.update.assert_not_awaited()
        assert spawn.calls == [slot], "the new loop's first turn was wrongly suppressed"

    @pytest.mark.asyncio
    async def test_same_loop_with_a_changed_instruction_is_not_stopped(self) -> None:
        """Generation fence: a stale verdict recorded under an OLD config
        generation must not stop the loop whose generation has advanced. The
        guard passes the captured (old) generation to update(); the atomic fence
        refuses (returns the loop still active), so the loop fires."""
        orch = _orchestrator()
        loop = _loop()
        loop.config_generation = 3  # the loop's CURRENT generation
        # update() fence refuses -> returns the loop unchanged (still active).
        orch.autonudge_svc.update = AsyncMock(return_value=loop)
        slot = _slot()
        slot._last_turn_structural_terminal = True
        slot._last_turn_structural_terminal_loop_id = loop.id
        # verdict recorded under an OLDER generation than the loop now carries
        slot._last_turn_structural_terminal_loop_gen = 1
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(loop) is True
        # The guard DID consult the fence (passing the stale generation) but the
        # fence refused, so the loop was dispatched, not suppressed.
        orch.autonudge_svc.update.assert_awaited_once_with(
            loop.id,
            active=False,
            stopped_reason=gw.STRUCTURAL_TERMINAL_REASON,
            expected_generation=1,
        )
        assert spawn.calls == [
            slot
        ], "a re-armed loop with a new instruction was wrongly suppressed"

    @pytest.mark.asyncio
    async def test_clean_last_turn_fires_normally(self) -> None:
        """The guard is inert unless the last turn was structurally terminal."""
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        slot = _slot()
        slot._last_turn_structural_terminal = False
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(_loop()) is True
        orch.autonudge_svc.update.assert_not_awaited()
        assert spawn.calls == [slot]

    @pytest.mark.asyncio
    async def test_structured_monitor_wake_is_out_of_scope(self) -> None:
        """A structured monitor wake carries its own context, not the repeated
        prompt, so the structural-terminal guard must not touch it."""
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        slot = _slot()
        slot._last_turn_structural_terminal = True
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        structured = _loop()
        structured.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        spawned: list[asyncio.Task] = []

        def _spawn(_state, _slot, coro):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        orch.autonudge_svc.monitor_dispatch_is_authorized.return_value = True
        with (
            patch.object(gw, "spawn_guarded_turn", _spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_run_chat_through_monitor_boundary),
        ):
            result = await orch._fire_dashboard_nudge(structured, "[Monitor wake]")
            if spawned:
                await spawned[0]
        # The guard did not stop the loop; the wake followed its own dispatch
        # contract (it dispatched, so a MonitorDispatchResult, never a bool).
        orch.autonudge_svc.update.assert_not_awaited()
        assert isinstance(result, gw.MonitorDispatchResult)


class TestModelRefusedGuard:
    """A message loop must STOP once its own cycle is declined by the model.

    A refusal is deterministic for one model and the fallback never runs unattended,
    so the fire path stops the loop with ``model_refused`` and notifies the owner once.
    """

    @staticmethod
    def _refused_slot(loop: NudgeLoop, *, gen: int | None = None) -> MagicMock:
        slot = _slot()
        slot._last_turn_model_refused_loop_id = loop.id
        slot._last_turn_model_refused_loop_gen = loop.config_generation if gen is None else gen
        return slot

    @pytest.mark.asyncio
    async def test_a_refused_cycle_stops_the_loop_and_notifies_once(self) -> None:
        orch = _orchestrator()
        loop = _loop()
        before = loop.cycle_count
        stopped = _loop()
        stopped.active = False
        stopped.stopped_reason = gw.MODEL_REFUSED_REASON
        orch.autonudge_svc.update = AsyncMock(return_value=stopped)
        orch.dashboard_state.get_slot = MagicMock(return_value=self._refused_slot(loop))
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
            patch.object(orch, "_notify_nudge_expired") as notify,
        ):
            assert await orch._fire_dashboard_nudge(loop) is False
        orch.autonudge_svc.update.assert_awaited_once_with(
            loop.id,
            active=False,
            stopped_reason=gw.MODEL_REFUSED_REASON,
            expected_generation=loop.config_generation,
        )
        notify.assert_called_once_with(stopped)
        orch.autonudge_svc.remove.assert_not_awaited()
        assert spawn.calls == [], "a refused prompt was fired into the same model again"
        assert loop.cycle_count == before

    @pytest.mark.asyncio
    async def test_a_kept_manual_pause_is_not_announced_as_a_refusal(self) -> None:
        """A pause the user landed first keeps its reason, so no refusal notice."""
        orch = _orchestrator()
        loop = _loop()
        paused = _loop()
        paused.active = False
        paused.stopped_reason = "manual"
        orch.autonudge_svc.update = AsyncMock(return_value=paused)
        orch.dashboard_state.get_slot = MagicMock(return_value=self._refused_slot(loop))
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
            patch.object(orch, "_notify_nudge_expired") as notify,
        ):
            assert await orch._fire_dashboard_nudge(loop) is False
        notify.assert_not_called()
        assert spawn.calls == []

    @pytest.mark.asyncio
    async def test_a_refusal_naming_another_loop_does_not_stop_this_one(self) -> None:
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        slot = _slot()
        slot._last_turn_model_refused_loop_id = "old-loop"
        slot._last_turn_model_refused_loop_gen = 0
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(_loop()) is True
        orch.autonudge_svc.update.assert_not_awaited()
        assert spawn.calls == [slot]

    @pytest.mark.asyncio
    async def test_a_revised_instruction_is_not_stopped_by_a_stale_refusal(self) -> None:
        orch = _orchestrator()
        loop = _loop()
        loop.config_generation = 3
        # The fence refuses the stale verdict and returns the loop still active.
        orch.autonudge_svc.update = AsyncMock(return_value=loop)
        slot = self._refused_slot(loop, gen=1)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
            patch.object(orch, "_notify_nudge_expired") as notify,
        ):
            assert await orch._fire_dashboard_nudge(loop) is True
        orch.autonudge_svc.update.assert_awaited_once_with(
            loop.id,
            active=False,
            stopped_reason=gw.MODEL_REFUSED_REASON,
            expected_generation=1,
        )
        notify.assert_not_called()
        assert spawn.calls == [slot]

    def test_the_stop_is_system_imposed_and_re_armable(self) -> None:
        """Kept over nothing the user did, and displaceable by a later arm."""
        from kiro_crew.autonudge_service import model

        assert gw.MODEL_REFUSED_REASON in model._KEPT_STOP_REASONS
        assert gw.MODEL_REFUSED_REASON in model._REPLACEABLE_LOOP_STOP_REASONS

    @pytest.mark.asyncio
    async def test_a_slot_with_no_refusal_fires_normally(self) -> None:
        """A bare mock slot's auto-attribute is not a loop id."""
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        slot = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            assert await orch._fire_dashboard_nudge(_loop()) is True
        orch.autonudge_svc.update.assert_not_awaited()
        assert spawn.calls == [slot]


class TestChannelStructuralTerminalHelper:
    """The channel-adapter counterpart: a channel loop runs its turn inline and
    holds the exception, so it stops the loop directly off the exception's
    ``structural_terminal`` verdict rather than through the slot flag.

    Pins ``_stop_message_loop_if_structural_terminal``, the shared seam the
    slack fire adapter's ``except`` calls.
    """

    def _malformed_exc(self):
        from kiro_crew.acp.client import AcpError

        exc = AcpError("The request was rejected as malformed.", transient=False)
        exc.structural_terminal = True
        return exc

    @pytest.mark.asyncio
    async def test_structural_terminal_exception_stops_a_message_loop(self) -> None:
        orch = _orchestrator()
        loop = _loop()
        stopped_loop = _loop()
        stopped_loop.active = False
        orch.autonudge_svc.update = AsyncMock(return_value=stopped_loop)
        stopped = await orch._stop_message_loop_if_structural_terminal(
            loop, self._malformed_exc(), wake_message=None, fired_generation=loop.config_generation
        )
        assert stopped is True
        orch.autonudge_svc.update.assert_awaited_once_with(
            loop.id,
            active=False,
            stopped_reason=gw.STRUCTURAL_TERMINAL_REASON,
            expected_generation=loop.config_generation,
        )

    @pytest.mark.asyncio
    async def test_non_structural_exception_leaves_the_loop_alone(self) -> None:
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        loop = _loop()
        stopped = await orch._stop_message_loop_if_structural_terminal(
            loop,
            RuntimeError("a transient boom"),
            wake_message=None,
            fired_generation=loop.config_generation,
        )
        assert stopped is False
        orch.autonudge_svc.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_structured_monitor_wake_is_never_stopped_by_it(self) -> None:
        orch = _orchestrator()
        orch.autonudge_svc.update = AsyncMock()
        loop = _loop()
        stopped = await orch._stop_message_loop_if_structural_terminal(
            loop,
            self._malformed_exc(),
            wake_message="[Monitor wake]",
            fired_generation=loop.config_generation,
        )
        assert stopped is False
        orch.autonudge_svc.update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_instruction_changed_in_flight_is_not_stopped(self) -> None:
        """Item 4 via the generation fence: a concurrent PATCH advances the
        loop's config generation while the inline turn runs (possibly A->B->A).
        The helper passes the fire-time generation to update(); the atomic fence
        refuses (returns the loop still active), so the reconfigured loop is not
        stopped on the old instruction's failure."""
        orch = _orchestrator()
        loop = _loop()
        loop.config_generation = 4  # advanced since fire time
        # update()'s fence refuses the stale stop -> returns the loop active.
        orch.autonudge_svc.update = AsyncMock(return_value=loop)
        stopped = await orch._stop_message_loop_if_structural_terminal(
            loop,
            self._malformed_exc(),
            wake_message=None,
            fired_generation=1,  # captured BEFORE the concurrent PATCH
        )
        assert (
            stopped is False
        ), "a loop reconfigured mid-turn was wrongly stopped on the old failure"
        orch.autonudge_svc.update.assert_awaited_once_with(
            loop.id,
            active=False,
            stopped_reason=gw.STRUCTURAL_TERMINAL_REASON,
            expected_generation=1,
        )


class TestFireScopesTheTurnToTheConfigGeneration:
    """The fire path must hand ``_run_chat`` the loop's live ``config_generation``
    for BOTH fire shapes, so the failed-cycle charge and the structural-terminal
    verdict scope to the generation the turn actually fired under.

    A literal ``0`` on the ``wake_message`` arm passes every other test, yet a stale
    completion of a revised loop would then wrongly stop it.
    """

    @staticmethod
    def _running_spawn(spawned: list[asyncio.Task]):
        """A ``spawn_guarded_turn`` stand-in that RUNS the dispatch coroutine (so
        the real ``_run_chat`` call is reached), unlike ``_fake_spawn`` which
        closes it. Mirrors the structured-monitor test's ``_spawn``."""

        def _spawn(_state, _slot, coro, **_kw):
            task = asyncio.create_task(coro)
            spawned.append(task)
            return task

        return _spawn

    @pytest.mark.asyncio
    async def test_a_wake_message_fire_passes_the_live_config_generation(self) -> None:
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        # The wake_message shape is the structured-monitor wake (the arm whose
        # generation capture was unpinned); build it exactly as the passing
        # structured-monitor test does.
        loop = _loop()
        loop.config_generation = 9  # distinctive, non-zero, != the default 0
        loop.monitor = MonitorState(
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            created_ts=1_000.0,
            last_wake_fingerprint="failure-a",
            wake_in_flight=True,
        )
        orch.autonudge_svc.monitor_dispatch_is_authorized.return_value = True
        spawned: list[asyncio.Task] = []
        run_chat = AsyncMock(side_effect=_run_chat_through_monitor_boundary)
        with (
            patch.object(gw, "spawn_guarded_turn", self._running_spawn(spawned)),
            patch("kiro_crew.dashboard.chat._run_chat", new=run_chat),
        ):
            assert isinstance(
                await orch._fire_dashboard_nudge(loop, "[Monitor wake]"),
                gw.MonitorDispatchResult,
            )
            await asyncio.gather(*spawned)
        run_chat.assert_awaited()
        kwargs = run_chat.await_args.kwargs
        assert kwargs["_directive_loop_id"] == loop.id
        assert kwargs["_directive_loop_gen"] == 9, (
            "the wake_message fire must pass loop.config_generation, not a literal "
            "0 -- a stale completion would otherwise match a generation no revised "
            "loop ever holds"
        )

    @pytest.mark.asyncio
    async def test_a_plain_nudge_fire_passes_the_live_config_generation(self) -> None:
        orch = _orchestrator()
        live = _slot()
        orch.dashboard_state.get_slot = MagicMock(return_value=live)
        loop = _loop()
        loop.config_generation = 4
        spawned: list[asyncio.Task] = []
        run_chat = AsyncMock()
        with (
            patch.object(gw, "spawn_guarded_turn", self._running_spawn(spawned)),
            patch("kiro_crew.dashboard.chat._run_chat", new=run_chat),
        ):
            # The plain-nudge shape (wake_message is None).
            assert await orch._fire_dashboard_nudge(loop) is True
            await asyncio.gather(*spawned)
        run_chat.assert_awaited()
        kwargs = run_chat.await_args.kwargs
        assert kwargs["_directive_loop_id"] == loop.id
        assert kwargs["_directive_loop_gen"] == 4


class TestAWakeRechecksTheSlotAfterItsAdmissionHop:
    """A crew/member slot's admission check hops a thread; a person's turn can start
    in that hop, and the wake must then not start a second turn on the slot."""

    @staticmethod
    def _blocking_admits(entered: asyncio.Event, release: asyncio.Event):
        async def _admits(_loop, _slot) -> bool:
            entered.set()
            await release.wait()
            return True

        return _admits

    async def _fire(self, *, a_turn_starts: bool):
        orch = _orchestrator()
        loop = _loop()
        slot = _slot()
        slot.mode = "crew"
        person_turn = MagicMock(name="person-turn")
        slot.task = None
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        entered, release = asyncio.Event(), asyncio.Event()
        orch._dashboard_mode_admits = self._blocking_admits(entered, release)
        spawn = _fake_spawn()
        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=AsyncMock()),
        ):
            fire = asyncio.ensure_future(orch._fire_dashboard_nudge(loop))
            await await_until(entered, what="the admission hop")
            if a_turn_starts:
                slot.running = True
                slot.task = person_turn
            release.set()
            result = await await_until(fire, what="the fire")
        return result, spawn.calls, slot, person_turn

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's recheck; main spawns
    async def test_a_turn_that_starts_in_the_hop_keeps_the_slot(self) -> None:
        result, spawned, slot, person_turn = await self._fire(a_turn_starts=True)
        assert spawned == [], "the wake started a second turn on a running slot"
        assert slot.task is person_turn
        assert result is False

    @pytest.mark.asyncio
    async def test_with_nothing_started_the_wake_dispatches_as_before(self) -> None:
        result, spawned, slot, _person = await self._fire(a_turn_starts=False)
        assert spawned == [slot]
        assert result is True
