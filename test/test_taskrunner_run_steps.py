"""Running a planned project's steps within the run's bounds.

The watchdog notices and cancels a stalled step on the awake clock, the
global timeout counts from the run's start stamp, a dead process is caught by its
heartbeat, the token budget stops a run, dependency groups run in order, and a
semaphore keeps the parallel steps at the configured cap without a batch stall.
The shared doubles live in ``taskrunner_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from taskrunner_helpers import (
    _GENEROUS_DEADLINE,
    _make_mock_sessions,
)

import kiro_crew.taskrunner as taskrunner_module
from kiro_crew import platform_compat
from kiro_crew.taskrunner import (
    _STALL_CANCEL_TIMEOUT,
    _STALL_TIMEOUT,
    Step,
    StepStatus,
    TaskRun,
    TaskRunner,
)
from kiro_crew.testing.wait import async_wait_until, await_until, finished


class _SteppedClock:
    """Stands in for the ``time`` module: seconds pass only when a test says so.

    ``monotonic()`` and ``awake_now()`` follow the real passage of time the test
    scripts; ``time()`` follows it too, plus any wall-clock step on top. A Windows
    sleep moves ``time()`` and ``monotonic()`` (GetTickCount64 counts it) but not
    ``awake_now()``. Every other name is the real module's.
    """

    def __init__(self) -> None:
        self._wall = 1_800_000_000.0
        self._mono = 5_000.0
        self._awake = 9_000.0

    def time(self) -> float:
        return self._wall

    def monotonic(self) -> float:
        return self._mono

    def awake_now(self) -> float:
        return self._awake

    def advance(self, passed: float, *, step: float = 0.0, suspend: float = 0.0) -> None:
        self._awake += passed
        self._mono += passed + suspend
        self._wall += passed + step + suspend

    def __getattr__(self, name: str) -> Any:
        import time as _time

        return getattr(_time, name)


async def _run_watchdog(
    monkeypatch: pytest.MonkeyPatch,
    runner: TaskRunner,
    run: TaskRun,
    *,
    ticks: int,
    alive: bool = True,
    on_check: Callable[[int], None] | None = None,
) -> None:
    """Run ``runner._watchdog_loop(run)`` through exactly *ticks* ticks, then let it return.

    A tick is one pass of the loop: it waits ``_HEARTBEAT_INTERVAL``, asks the session
    manager whether the step's process is alive, then measures the stall. The wait is the
    product's own delay, zeroed through the facade, so no real time passes and no stdlib
    sleep is patched. The session manager answers *alive* to every check, and the
    *ticks*-th check moves the run out of ``running``, which is the loop's own exit: that
    tick still finishes and no later one starts. ``on_check(n)`` runs inside the *n*-th
    check, after the step key was read.
    """
    monkeypatch.setattr(taskrunner_module, "_HEARTBEAT_INTERVAL", 0)
    checks = 0

    async def _is_provider_alive(_step_key: str) -> bool:
        nonlocal checks
        checks += 1
        if on_check is not None:
            on_check(checks)
        if checks >= ticks:
            run.status = "completed"
        return alive

    runner._sessions.is_provider_alive = _is_provider_alive  # type: ignore[method-assign]
    await finished(runner._watchdog_loop(run), "the watchdog loop")
    assert checks == ticks, f"the watchdog made {checks} liveness check(s), not {ticks}"


# ── 12.1e: Task Watchdog ──


class TestWatchdog:
    @pytest.fixture(autouse=True)
    # nosemgrep: kirocrew.test-autouse-shared-monkeypatch -- class-scoped autouse fixture moved verbatim; no test in its class calls monkeypatch.undo()
    def _passthrough_sandbox(self, monkeypatch):
        """TestWatchdog runs the real ``TaskRunner.run()`` which reaches
        ``git_coord.init_workspace`` → ``sandboxed_spawn_argv`` → ``wrap_argv``,
        raising on hosts without an OS-level sandbox backend (e.g. the dry-run
        build fleet). These tests exercise watchdog/timeout logic, not sandbox
        availability, so run commands unwrapped in-test (same pattern as
        TestGitCoord)."""
        import os as _os

        from kiro_crew import git_coord

        monkeypatch.setattr(
            git_coord,
            "sandboxed_spawn_argv",
            lambda argv, *a, **k: (list(argv), dict(_os.environ), None),
        )

    @pytest.mark.asyncio
    async def test_watchdog_stall_notification(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Watchdog sends notification when no progress in _STALL_TIMEOUT."""
        import time

        sessions = _make_mock_sessions()

        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.current_task = 3
        run.started_at = time.time()
        run.last_task_time = time.time() - _STALL_TIMEOUT - 60

        # Run watchdog for one tick then stop
        await _run_watchdog(monkeypatch, runner, run, ticks=1)

        assert any("stalled" in t.lower() for t, _ in notifications)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("passed", "step", "suspend", "cancelled"),
        [
            (5.0, 0.0, 0.0, False),
            (5.0, 2 * 3600.0 + 60, 0.0, False),
            (_STALL_CANCEL_TIMEOUT + 60.0, 0.0, 0.0, True),
            (_STALL_CANCEL_TIMEOUT + 60.0, -3600.0, 0.0, True),
            (30.0, 0.0, 7_500.0, False),
        ],
        ids=[
            "progressing",
            "progressing_forward_step",
            "stalled",
            "stalled_backward_step",
            "windows_sleep",
        ],
    )
    async def test_watchdog_measures_stalls_on_the_monotonic_clock(
        self,
        monkeypatch: pytest.MonkeyPatch,
        passed: float,
        step: float,
        suspend: float,
        cancelled: bool,
    ) -> None:
        """A wall-clock step or a sleep neither cancels a progressing task nor spares a stalled one.

        *passed* seconds really pass after the last progress stamp, the wall
        clock also steps by *step*, and the host then sleeps *suspend* seconds
        the way Windows does (``time.monotonic()`` counts it). Read from the wall
        clock, the forward step reset a task that progressed 5 s ago and the
        backward step left a stalled one alone; read from ``time.monotonic()``,
        the Windows sleep reset a task that progressed 30 s before it.
        """
        clock = _SteppedClock()
        monkeypatch.setattr(taskrunner_module, "time", clock)
        monkeypatch.setattr(platform_compat, "awake_now", clock.awake_now)
        sessions = _make_mock_sessions()
        sessions.is_provider_alive = AsyncMock(return_value=True)
        runner = TaskRunner(sessions=sessions, auto_test=False)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.current_task = 1
        run.started_at = run.last_task_time = clock.time()
        ticks = [lambda: clock.advance(passed, step=step, suspend=suspend)]

        async def _tick(_secs: float) -> None:
            if not ticks:
                raise asyncio.CancelledError()
            ticks.pop(0)()

        class _AsyncioWithSleep:
            """The watchdog's own ``asyncio`` with a scripted ``sleep``; the rest is real."""

            sleep = staticmethod(_tick)

            def __getattr__(self, name: str):
                return getattr(asyncio, name)

        monkeypatch.setattr(taskrunner_module, "asyncio", _AsyncioWithSleep())
        await runner._watchdog_loop(run)

        assert sessions.reset.await_count == (1 if cancelled else 0), (
            f"{passed:.0f} s after the last progress, with a {step:+.0f} s wall-clock step "
            f"and a {suspend:.0f} s sleep, the watchdog reset the step's session "
            f"{sessions.reset.await_count} time(s)"
        )
        assert (run.task_id in runner._stall_cancelled_ids) is cancelled

    @pytest.mark.asyncio
    async def test_watchdog_exits_when_not_running(self, tmp_path: Path) -> None:
        """Watchdog exits when run status changes from running."""
        sessions = _make_mock_sessions()
        runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="completed")

        # Exits before its first heartbeat sleep, so the bound is never reached.
        assert await asyncio.wait_for(runner._watchdog_loop(run), _GENEROUS_DEADLINE) is None
        assert run.status == "completed"
        assert runner._stall_cancelled_ids == set()

    @pytest.mark.asyncio
    async def test_watchdog_no_stall_when_recent_progress(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Watchdog does NOT notify when last_task_time is recent."""
        import time

        sessions = _make_mock_sessions()
        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.started_at = time.time()
        run.last_task_time = time.time()  # just now

        await _run_watchdog(monkeypatch, runner, run, ticks=1)

        assert not any("stalled" in t.lower() for t, _ in notifications)

    @pytest.mark.asyncio
    async def test_watchdog_resets_correct_session_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Watchdog must reset the session key matching the current task index."""
        import time

        sessions = _make_mock_sessions()
        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.task_id = "plan_123"
        run.current_task = 3
        run.started_at = time.time()
        run.last_task_time = time.time() - _STALL_CANCEL_TIMEOUT - 60

        await _run_watchdog(monkeypatch, runner, run, ticks=1)

        assert runner._stall_cancelled_ids == {"plan_123"}
        assert [t for t, _ in notifications] == ["[t] Watchdog: cancelling stalled task"]
        sessions.reset.assert_called_with("taskrunner:plan_123:task3")

    @pytest.mark.asyncio
    async def test_watchdog_uses_run_fields_not_runner(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Watchdog reads last_task_time and current_task from run, not runner."""
        import time

        sessions = _make_mock_sessions()
        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.started_at = time.time()
        run.last_task_time = time.time()  # recent — should NOT stall

        # Set decoy on runner (the old bug) — watchdog must ignore this
        runner._last_task_time = 0.0  # type: ignore[attr-defined]

        await _run_watchdog(monkeypatch, runner, run, ticks=1)

        # If watchdog read runner._last_task_time (0.0), it would stall-notify.
        # It should read run.last_task_time (recent) and NOT notify.
        assert not any("stalled" in t.lower() for t, _ in notifications)


class TestGlobalTimeoutClock:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("passed", "step", "suspend", "timed_out"),
        [
            (5.0, 0.0, 0.0, False),
            (5.0, 2 * 3600.0, 0.0, False),
            (2 * 3600.0, 0.0, 0.0, True),
            (2 * 3600.0, -3 * 3600.0, 0.0, True),
            (5.0, 0.0, 4_000.0, False),
        ],
        ids=["healthy", "healthy_forward_step", "over", "over_backward_step", "windows_sleep"],
    )
    async def test_executor_measures_the_global_timeout_on_the_monotonic_clock(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        passed: float,
        step: float,
        suspend: float,
        timed_out: bool,
    ) -> None:
        """A wall-clock step or a sleep neither fails a run in its timeout nor spares a late one.

        The first step really takes *passed* seconds, the wall clock also steps by
        *step*, and the host then sleeps *suspend* seconds the way Windows does
        (``time.monotonic()`` counts it). The executor checks the 1 h timeout before
        the second step. Read as ``time.time() - started_at``, the forward step failed
        a run 5 s old with "Global timeout exceeded" and the backward step let a run
        2 h old start another step; read from ``time.monotonic()``, the Windows sleep
        failed a run 5 s old.
        """
        clock = _SteppedClock()
        monkeypatch.setattr(taskrunner_module, "time", clock)
        monkeypatch.setattr(platform_compat, "awake_now", clock.awake_now)
        runner = TaskRunner(
            sessions=_make_mock_sessions(),
            auto_test=False,
            work_dir=tmp_path,
            global_timeout=3600.0,
        )
        runner._notify = AsyncMock()
        executed: list[int] = []

        async def _execute(run, task, hk="", session_key=""):
            executed.append(task.index)
            if task.index == 1:
                clock.advance(passed, step=step, suspend=suspend)
            task.status = StepStatus.PASSED
            return True

        runner._execute_single_task = _execute
        run = TaskRun(task_id="gt", spec_path="", spec_content="s", status="running")
        run.started_at = run.last_task_time = clock.time()
        run.tasks = [
            Step(index=1, title="A", description="d"),
            Step(index=2, title="B", description="d", depends_on=[1]),
        ]

        await runner._execute_tasks(run, "hk")

        assert executed == ([1] if timed_out else [1, 2]), (
            f"{passed:.0f} s into the run, with a {step:+.0f} s wall-clock step "
            f"and a {suspend:.0f} s sleep, the executor ran steps {executed} "
            f"({run.status}: {run.error!r})"
        )
        assert (run.status == "failed" and "Global timeout" in run.error) is timed_out

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("passed", "step", "timed_out"),
        [
            (5.0, 0.0, False),
            (5.0, 2 * 3600.0, False),
            (2 * 3600.0, -3 * 3600.0, True),
        ],
        ids=["no_step", "forward_step", "over_backward_step"],
    )
    async def test_the_global_timeout_counts_from_the_run_start_stamp(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        passed: float,
        step: float,
        timed_out: bool,
    ) -> None:
        """The age is taken where ``execute_plan`` stamps the start, not at the executor's entry.

        The clock moves after the start is stamped and before the executor's first
        check: *passed* seconds pass and the wall clock steps by *step*. An age read
        from the wall clock there failed a run 5 s old, or let a run 2 h old run.
        """
        clock = _SteppedClock()
        monkeypatch.setattr(taskrunner_module, "time", clock)
        monkeypatch.setattr(platform_compat, "awake_now", clock.awake_now)
        runner = TaskRunner(
            sessions=_make_mock_sessions(),
            auto_test=False,
            work_dir=tmp_path,
            global_timeout=3600.0,
        )
        runner._decompose = AsyncMock(
            return_value=[Step(index=1, title="Implement", description="make the change")]
        )
        run = await runner.plan("implement the feature")
        execute_tasks = runner._execute_tasks

        async def _after_the_stamp(project, history_key):
            clock.advance(passed, step=step)
            await execute_tasks(project, history_key)

        async def _execute(project, task, hk="", session_key=""):
            task.status = StepStatus.PASSED
            return True

        runner._execute_tasks = _after_the_stamp
        runner._execute_single_task = _execute

        await runner.execute_plan(run.task_id)
        await asyncio.wait_for(runner._tasks[run.task_id], timeout=_GENEROUS_DEADLINE)

        assert (run.status == "failed" and "Global timeout" in run.error) is timed_out, (
            f"{passed:.0f} s after the start stamp, with a {step:+.0f} s wall-clock step, "
            f"the run ended {run.status} ({run.error!r})"
        )


# ── Phase 12.2: Active Stall Recovery ──


class TestActiveStallRecovery:
    @pytest.mark.asyncio
    async def test_watchdog_cancels_stalled_step(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Watchdog resets session after _STALL_CANCEL_TIMEOUT."""
        import time

        sessions = _make_mock_sessions()

        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.current_task = 1
        run.started_at = time.time()
        run.last_task_time = time.time() - _STALL_CANCEL_TIMEOUT - 60

        await _run_watchdog(monkeypatch, runner, run, ticks=1)

        assert run.task_id in runner._stall_cancelled_ids
        sessions.reset.assert_called()
        assert any("cancelling" in t.lower() for t, _ in notifications)

    @pytest.mark.asyncio
    async def test_watchdog_heartbeat_detects_dead_process(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Watchdog resets session when ACP process is dead (heartbeat check)."""
        import time

        sessions = _make_mock_sessions()

        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.task_id = "plan_42"
        run.current_task = 2
        run.started_at = time.time()
        run.last_task_time = time.time()  # recent — no stall

        # Run watchdog for 2 ticks (need 2 consecutive dead checks to trigger reset);
        # is_provider_alive returns False → process is dead
        await _run_watchdog(monkeypatch, runner, run, ticks=2, alive=False)

        sessions.reset.assert_called_with("taskrunner:plan_42:task2")
        assert any("process died" in t.lower() for t, _ in notifications)

    @pytest.mark.asyncio
    async def test_watchdog_heartbeat_resets_count_on_task_change(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """dead_process_count resets when current_task changes between ticks."""
        import time

        sessions = _make_mock_sessions()
        notifications: list[tuple[str, str]] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notifications.append((title, body))

        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.task_id = "plan_99"
        run.current_task = 1
        run.started_at = time.time()
        run.last_task_time = time.time()

        def _change_task(check: int) -> None:
            if check == 1:
                run.current_task = 2  # task1's check is in flight; the next tick checks task2

        # Always report dead; stop after task2's first check
        await _run_watchdog(monkeypatch, runner, run, ticks=2, alive=False, on_check=_change_task)

        # Each task got one dead check, under the threshold of 2: no notice, no reset.
        assert notifications == []
        sessions.reset.assert_not_called()


# ── Phase 12.2: Token Budget ──


class TestTokenBudget:
    @pytest.mark.asyncio
    async def test_token_budget_exceeded(self, tmp_path: Path) -> None:
        """Token budget exceeded → task fails."""
        spec = tmp_path / "TASK.md"
        spec.write_text("# Feature", encoding="utf-8")

        sessions = _make_mock_sessions()

        from kiro_crew.providers.base import LLMEvent

        step_json = json.dumps(
            [
                {"title": "Task ", "description": "d"},
                {"title": "Task ", "description": "d", "depends_on": [1]},
            ]
        )

        decompose_provider = MagicMock()

        async def _decompose_stream(msg: str):
            yield LLMEvent(kind="text_chunk", text=step_json)
            yield LLMEvent(kind="complete")

        decompose_provider.stream = _decompose_stream
        decompose_provider.approve_tool = AsyncMock()
        decompose_provider.context_usage_pct = MagicMock(return_value=0.0)

        # Step provider that generates lots of text (tokens)
        step_provider = MagicMock()

        async def _step_stream(msg: str):
            yield LLMEvent(kind="text_chunk", text="x" * 4000)  # ~1000 tokens
            yield LLMEvent(kind="complete")

        step_provider.stream = _step_stream
        step_provider.approve_tool = AsyncMock()
        step_provider.context_usage_pct = MagicMock(return_value=0.0)

        async def _get_or_create(key: str, agent=None, cwd=None, **kwargs):
            if "decompose" in key:
                return decompose_provider, True, False
            return step_provider, True, False

        sessions.get_or_create = _get_or_create

        runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path, token_budget=500)

        with patch.object(runner, "self_review", return_value=True):
            result = await runner.run(spec)

        assert result.status == "failed"
        assert "Token budget" in result.error

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", ["tokens", "time"])
    @pytest.mark.parametrize("plan", ["queued", "revised"])
    async def test_no_step_starts_once_a_limit_is_used_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, plan: str
    ) -> None:
        """Asked before each step, not only before its group: step 1 uses the limit up."""
        clock = _SteppedClock()
        monkeypatch.setattr(taskrunner_module, "time", clock)
        monkeypatch.setattr(platform_compat, "awake_now", clock.awake_now)
        runner = TaskRunner(
            sessions=_make_mock_sessions(),
            auto_test=False,
            work_dir=tmp_path,
            token_budget=500,
            global_timeout=3600.0,  # flake-ok: read from the stepped clock, not real time
        )
        runner._notify = AsyncMock()
        runner._max_parallel_steps = 1  # as in a git run: step 2 is queued behind step 1
        pair = [Step(index=i, title=f"S{i}", description="d") for i in (1, 2)]
        broken = Step(index=1, title="S0", description="d")
        runner._decompose = AsyncMock(return_value=pair)
        executed: list[Step] = []

        async def _execute(run, task, hk="", session_key=""):
            executed.append(task)
            if task is pair[0]:
                run.tokens_used += 500 if limit == "tokens" else 0
                if limit == "time":
                    clock.advance(2 * 3600.0)
            task.status = StepStatus.FAILED if task is broken else StepStatus.PASSED
            return task is not broken

        runner._execute_single_task = _execute
        run = TaskRun(task_id="lim", spec_path="", spec_content="s", status="running")
        run.started_at = run.last_task_time = clock.time()
        run.tasks = [broken] if plan == "revised" else list(pair)

        await runner._execute_tasks(run, "hk")

        assert [t for t in executed if t is not broken] == pair[:1]
        assert pair[1].status is StepStatus.PENDING
        assert run.status == "failed"
        assert ("Token budget" if limit == "tokens" else "Global timeout") in run.error
        told = [c.args[0] for c in runner._notify.await_args_list]
        assert told.count("Error: Token budget exceeded") == (limit == "tokens")
        assert told.count("Error: Task timed out") == (limit == "time")

    @pytest.mark.asyncio
    async def test_a_step_that_waited_past_the_limit_for_its_slot_does_not_start(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = TaskRunner(
            sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path, token_budget=500
        )
        runner._notify = AsyncMock()
        runner._task_admission = MagicMock()
        run = TaskRun(task_id="slot", spec_path="", spec_content="s", status="running")
        step = Step(index=1, title="A", description="d")
        run.tasks = [step]
        row = MagicMock(cancel_async=AsyncMock(), running_async=AsyncMock(return_value=True))

        async def _admit(_run, _step):
            run.tokens_used = 500  # another step of the run spent them meanwhile
            return row

        runner._taskq_admit_step = _admit
        body = AsyncMock(return_value=True)
        monkeypatch.setattr(taskrunner_module, "execute_single_task", body)

        assert await runner._execute_single_task(run, step, "hk") is False

        body.assert_not_awaited()
        row.running_async.assert_not_awaited()
        row.cancel_async.assert_awaited_once()
        assert step.status is StepStatus.PENDING
        assert run.status == "failed" and "Token budget" in run.error

    def test_status_includes_tokens(self) -> None:
        sessions = _make_mock_sessions()
        runner = TaskRunner(sessions=sessions, auto_test=False)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running", tokens_used=500)
        run.task_id = "test_1"
        runner._runs["test_1"] = run
        s = runner.status()
        assert s["runs"][0]["tokens_used"] == 500


# ── Phase 12.2: Parallel Step Grouping ──


class TestParallelStepGrouping:
    def test_no_deps_all_parallel(self) -> None:
        """Steps with no dependencies → single parallel group."""
        steps = [
            Step(index=1, title="A", description="d"),
            Step(index=2, title="B", description="d"),
            Step(index=3, title="C", description="d"),
        ]
        groups = TaskRunner._group_parallel_tasks(steps)
        assert len(groups) == 1
        assert len(groups[0]) == 3

    def test_sequential_deps(self) -> None:
        """Each step depends on previous → all sequential."""
        steps = [
            Step(index=1, title="A", description="d"),
            Step(index=2, title="B", description="d", depends_on=[1]),
            Step(index=3, title="C", description="d", depends_on=[2]),
        ]
        groups = TaskRunner._group_parallel_tasks(steps)
        assert len(groups) == 3
        assert len(groups[0]) == 1
        assert groups[0][0].title == "A"
        assert groups[1][0].title == "B"
        assert groups[2][0].title == "C"

    def test_diamond_deps(self) -> None:
        """Diamond: A → B,C → D."""
        steps = [
            Step(index=1, title="A", description="d"),
            Step(index=2, title="B", description="d", depends_on=[1]),
            Step(index=3, title="C", description="d", depends_on=[1]),
            Step(index=4, title="D", description="d", depends_on=[2, 3]),
        ]
        groups = TaskRunner._group_parallel_tasks(steps)
        assert len(groups) == 3
        assert len(groups[0]) == 1  # A
        assert len(groups[1]) == 2  # B, C in parallel
        assert len(groups[2]) == 1  # D

    def test_empty_steps(self) -> None:
        groups = TaskRunner._group_parallel_tasks([])
        assert groups == []

    def test_parse_depends_on(self) -> None:
        sessions = _make_mock_sessions()
        runner = TaskRunner(sessions=sessions, auto_test=False)
        text = json.dumps(
            [
                {"title": "A", "description": "d"},
                {"title": "B", "description": "d", "depends_on": [1]},
            ]
        )
        steps = runner._parse_tasks(text)
        assert steps[0].depends_on == []
        assert steps[1].depends_on == [1]

    def test_parse_invalid_depends_on(self) -> None:
        """Non-list depends_on → treated as empty."""
        sessions = _make_mock_sessions()
        runner = TaskRunner(sessions=sessions, auto_test=False)
        text = json.dumps([{"title": "A", "description": "d", "depends_on": "invalid"}])
        steps = runner._parse_tasks(text)
        assert steps[0].depends_on == []


# ── Parallel Groups ──


class TestPartialResult:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("size", [12, 100, 1000])
    async def test_a_running_step_shows_its_text_whatever_its_pieces_are(
        self, tmp_path: Path, size: int
    ) -> None:
        """A harness may send its text in large pieces, or have them joined (``acp.text_join``)."""
        from kiro_crew.providers.base import LLMEvent

        spec = tmp_path / "TASK.md"
        spec.write_text("# Feature", encoding="utf-8")
        sessions = _make_mock_sessions()
        runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
        unshown: list[int] = []

        async def _stream(msg: str):
            yield LLMEvent(kind="text_chunk", text=json.dumps([{"title": "A", "description": "d"}]))
            yield LLMEvent(kind="complete")

        async def _step_stream(msg: str):
            (run,) = runner._runs.values()
            for said in range(size, 6001, size):
                yield LLMEvent(kind="text_chunk", text="x" * size)
                unshown.append(said - len(run.tasks[0].result))
            yield LLMEvent(kind="complete")

        async def _get_or_create(key: str, agent=None, cwd=None, **kwargs):
            provider = MagicMock()
            provider.stream = _stream if "decompose" in key else _step_stream
            provider.approve_tool = AsyncMock()
            provider.context_usage_pct = MagicMock(return_value=0.0)
            return provider, True, False

        sessions.get_or_create = _get_or_create
        with patch("kiro_crew.task_executor.self_review", return_value=True):
            result = await runner.run(spec)

        assert result.status == "completed"
        assert len(unshown) == 6000 // size
        assert max(unshown) < 600


class TestParallelGroups:
    @pytest.mark.asyncio
    async def test_parallel_group_runs_all_steps(self, tmp_path: Path) -> None:
        """Steps in a parallel group all execute (via asyncio.gather)."""
        spec = tmp_path / "TASK.md"
        spec.write_text("# Feature", encoding="utf-8")

        sessions = _make_mock_sessions()

        from kiro_crew.providers.base import LLMEvent

        # 3 independent steps (no deps → single parallel group)
        step_json = json.dumps(
            [
                {"title": "A", "description": "d"},
                {"title": "B", "description": "d"},
                {"title": "C", "description": "d"},
            ]
        )

        decompose_provider = MagicMock()

        async def _decompose_stream(msg: str):
            yield LLMEvent(kind="text_chunk", text=step_json)
            yield LLMEvent(kind="complete")

        decompose_provider.stream = _decompose_stream
        decompose_provider.approve_tool = AsyncMock()
        decompose_provider.context_usage_pct = MagicMock(return_value=0.0)

        execution_order: list[str] = []
        step_provider = MagicMock()

        async def _step_stream(msg: str):
            # Track execution order via the step title in the prompt
            for title in ("A", "B", "C"):
                if f"**{title}**" in msg:
                    execution_order.append(title)
                    break
            yield LLMEvent(kind="text_chunk", text="done")
            yield LLMEvent(kind="complete")

        step_provider.stream = _step_stream
        step_provider.approve_tool = AsyncMock()
        step_provider.context_usage_pct = MagicMock(return_value=0.0)

        async def _get_or_create(key: str, agent=None, cwd=None, **kwargs):
            if "decompose" in key:
                return decompose_provider, True, False
            return step_provider, True, False

        sessions.get_or_create = _get_or_create

        runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)

        with patch("kiro_crew.task_executor.self_review", return_value=True):
            result = await runner.run(spec)

        assert result.status == "completed"
        # All 3 should have run (order may vary but all present)
        assert len(execution_order) == 3


# ── Semaphore-based parallel scheduling (replaces batch loop) ──


class TestSemaphoreParallelScheduling:
    """Pin: _execute_tasks uses asyncio.Semaphore so that a finished slot is
    refilled immediately -- a slow step must NOT block idle slots.

    Regression: the old fixed-size batch loop caused batch-stall where one slow
    step blocked the entire batch even when other slots were free.
    """

    @staticmethod
    def _make_run(tmp_path: Path, n: int, task_id: str) -> TaskRun:
        tasks = [Step(index=i, title=f"t{i}", description="d") for i in range(1, n + 1)]
        run = TaskRun(
            spec_path=str(tmp_path / "spec.md"),
            spec_content="# spec",
            tasks=tasks,
            status="running",
            task_id=task_id,
            work_dir=str(tmp_path),
        )
        run.started_at = run.last_task_time = 1.0
        return run

    def _peak_tracker(self):
        state = {"active": 0, "peak": 0}
        lock = asyncio.Lock()
        release = asyncio.Event()

        async def _fake_exec(run, task, history_key="", session_key="") -> bool:
            async with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            # hold slot so concurrency overlaps, until the test has seen the slots fill
            await await_until(release, what="the test releasing the held steps")
            async with lock:
                state["active"] -= 1
            task.status = StepStatus.PASSED
            task.result = "ok"
            return True

        return state, release, _fake_exec

    @staticmethod
    async def _run_when_full(
        runner: TaskRunner, run: TaskRun, state: dict[str, int], release: asyncio.Event, slots: int
    ) -> None:
        """Run the group, and let its held steps go once *slots* of them run at once.

        The group dispatches every ready step at once, so a scheduler that opened more
        slots than it should has started the extra steps by the time the test reads the
        count, and the peak shows them. One that opened fewer never gets there, and the
        wait fails naming the count it reached.
        """
        group = asyncio.ensure_future(runner._execute_tasks(run, history_key=""))
        try:
            await async_wait_until(
                lambda: state["active"] >= slots,
                timeout=_GENEROUS_DEADLINE,
                describe=lambda: f"{state['active']} of the {slots} expected steps running",
            )
        finally:
            release.set()
        await finished(group, "the parallel group")

    @pytest.mark.asyncio
    async def test_semaphore_caps_concurrency_at_knob(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Peak concurrency == max_parallel_steps (3) when 8 tasks are dispatched.

        The host-safe ceiling is pinned high on purpose. A small CI runner
        computes a ceiling of 3, which equals the knob under test — the
        assertion would then hold even if the knob were ignored entirely, so
        without this the test proves nothing.
        """
        monkeypatch.setattr(
            "kiro_crew.taskrunner.compute_memory_sized_parallel_cap", lambda _cfg: 64
        )
        sessions = _make_mock_sessions()
        runner = TaskRunner(
            sessions=sessions, auto_test=False, work_dir=tmp_path, max_parallel_steps=3
        )
        state, release, fake_exec = self._peak_tracker()
        runner._execute_single_task = fake_exec  # type: ignore[assignment]

        run = self._make_run(tmp_path, n=8, task_id="cap_test")
        await self._run_when_full(runner, run, state, release, slots=3)

        assert state["peak"] == 3, f"expected peak concurrency 3, got {state['peak']}"
        assert all(t.status == StepStatus.PASSED for t in run.tasks)

    @pytest.mark.asyncio
    async def test_host_ceiling_still_caps_the_knob(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The host-safe ceiling is the upper bound; the knob may only lower it.

        Counterpart to the two tests above, which pin the ceiling out of the way
        to isolate the knob. This one pins it BELOW the knob to prove the OOM
        guard still wins — the property those tests deliberately stop covering.
        """
        monkeypatch.setattr(
            "kiro_crew.taskrunner.compute_memory_sized_parallel_cap", lambda _cfg: 2
        )
        runner = TaskRunner(
            sessions=_make_mock_sessions(),
            auto_test=False,
            work_dir=tmp_path,
            max_parallel_steps=6,
        )
        assert runner._max_parallel_steps == 2

    @pytest.mark.asyncio
    async def test_knob_lifts_above_legacy_cap_of_3(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A knob of 6 allows peak concurrency of 6, proving the legacy cap is gone.

        The host-safe ceiling is pinned high because it is derived from the
        machine's memory/CPU headroom: a small CI runner computes 3 — exactly the
        legacy value this test exists to disprove — so leaving it live makes the
        assertion depend on the runner's size rather than on the knob. The
        ceiling's own authority is covered by
        ``test_host_ceiling_still_caps_the_knob``.
        """
        monkeypatch.setattr(
            "kiro_crew.taskrunner.compute_memory_sized_parallel_cap", lambda _cfg: 64
        )
        sessions = _make_mock_sessions()
        runner = TaskRunner(
            sessions=sessions, auto_test=False, work_dir=tmp_path, max_parallel_steps=6
        )
        state, release, fake_exec = self._peak_tracker()
        runner._execute_single_task = fake_exec  # type: ignore[assignment]

        run = self._make_run(tmp_path, n=8, task_id="lift_test")
        await self._run_when_full(runner, run, state, release, slots=6)

        assert state["peak"] == 6, f"expected peak concurrency 6, got {state['peak']}"
        assert all(t.status == StepStatus.PASSED for t in run.tasks)

    @pytest.mark.asyncio
    async def test_no_batch_stall_slot_refilled_immediately(self, tmp_path: Path) -> None:
        """KEY REGRESSION TEST: With limit=2 and 4 tasks where task 1 is slow,
        task 3 must start BEFORE task 1 finishes (it fills the slot vacated by
        task 2). The old batch loop would block because task 1 and 2 were in
        the same batch, and task 3 could only start after that batch completed.
        """
        sessions = _make_mock_sessions()
        runner = TaskRunner(
            sessions=sessions, auto_test=False, work_dir=tmp_path, max_parallel_steps=2
        )

        # Events to sequence and observe ordering
        events: list[str] = []
        task2_started = asyncio.Event()
        task2_may_finish = asyncio.Event()
        task2_done = asyncio.Event()
        task3_started = asyncio.Event()
        task1_may_finish = asyncio.Event()

        async def _fake_exec(run, task, history_key="", session_key="") -> bool:
            idx = task.index
            events.append(f"start:{idx}")
            if idx == 1:
                # Slow task: waits until told to finish
                await await_until(task1_may_finish, what="the test letting task 1 finish")
            elif idx == 2:
                # Fast task: holds its slot until the test lets it go, then signals done
                task2_started.set()
                await await_until(task2_may_finish, what="the test letting task 2 finish")
                task2_done.set()
            elif idx == 3:
                # Must start while task 1 is still running (refills task 2's slot)
                task3_started.set()
            events.append(f"end:{idx}")
            task.status = StepStatus.PASSED
            task.result = "ok"
            return True

        runner._execute_single_task = _fake_exec  # type: ignore[assignment]
        run = self._make_run(tmp_path, n=4, task_id="stall_test")

        async def _orchestrate():
            # Wait for task 2 to finish, then verify task 3 starts before task 1 ends
            try:
                # Tasks 1 and 2 hold both slots when task 2 is let go. These waits end
                # before the gather's own bound, so a stall names the step it stalled at.
                await await_until(task2_started, what="task 2 starting", timeout=_GENEROUS_DEADLINE)
                task2_may_finish.set()
                await await_until(task2_done, what="task 2 finishing", timeout=_GENEROUS_DEADLINE)
                await await_until(
                    task3_started,
                    what="task 3 starting in the slot task 2 freed (BATCH STALL otherwise)",
                    timeout=_GENEROUS_DEADLINE,
                )
                assert task3_started.is_set(), (
                    "BATCH STALL: task 3 did not start after task 2 freed its slot; "
                    "this means the scheduler is still using fixed batches"
                )
            finally:
                # Now let task 1 finish
                task1_may_finish.set()

        await finished(
            asyncio.gather(
                runner._execute_tasks(run, history_key=""),
                _orchestrate(),
            ),
            "the run and its orchestrator",
        )

        assert all(t.status == StepStatus.PASSED for t in run.tasks)
        # task 3 started before task 1 ended -- proving slot was refilled immediately
        start3_idx = events.index("start:3")
        end1_idx = events.index("end:1")
        assert start3_idx < end1_idx, (
            f"task 3 started at index {start3_idx} but task 1 ended at {end1_idx}; "
            "expected task 3 to start BEFORE task 1 finishes (slot refill)"
        )


# ── A cancelled parallel step is a failed step, not a silent success ──


class TestParallelStepCancellation:
    """Pin: in a parallel group, a step that raises CancelledError is treated as
    a FAILED step.

    Regression: ``gather(..., return_exceptions=True)`` captures BaseException,
    so a cancelled step arrives as an ``asyncio.CancelledError`` instance. The
    old verdict ``isinstance(result, Exception) or not result`` missed it --
    ``CancelledError`` is not an ``Exception`` and is truthy -- so the run
    treated the cancelled step as a success and continued past it.
    """

    @pytest.mark.asyncio
    async def test_cancelled_parallel_step_fails_the_run(self, tmp_path: Path) -> None:
        sessions = _make_mock_sessions()
        runner = TaskRunner(
            sessions=sessions, auto_test=False, work_dir=tmp_path, max_parallel_steps=3
        )
        # Isolate the group verdict: a detected failure routes to _try_replan,
        # which here reports no revision so the run ends "failed".
        runner._try_replan = AsyncMock(return_value=False)  # type: ignore[method-assign]
        runner._notify = AsyncMock()  # type: ignore[method-assign]

        async def _fake_exec(run, task, history_key="", session_key="") -> bool:
            if task.index == 2:
                raise asyncio.CancelledError()
            task.status = StepStatus.PASSED
            task.result = "ok"
            return True

        runner._execute_single_task = _fake_exec  # type: ignore[assignment]

        # Three independent steps -> one parallel group; step 2 is cancelled.
        tasks = [Step(index=i, title=f"t{i}", description="d") for i in range(1, 4)]
        run = TaskRun(
            spec_path=str(tmp_path / "spec.md"),
            spec_content="# spec",
            tasks=tasks,
            status="running",
            task_id="cancel_test",
            work_dir=str(tmp_path),
        )
        run.started_at = run.last_task_time = 1.0

        await runner._execute_tasks(run, history_key="")

        # The cancelled step must be seen as a failure: the run tried to replan
        # and, getting none, ended "failed" -- never "running"/"completed".
        runner._try_replan.assert_awaited_once()
        assert runner._try_replan.await_args.args[1].index == 2
        assert run.status == "failed"


# ── stall cancel in a parallel group ──
# A stall cancel resets every in-progress step, not only ``run.current_task`` (the step
# that started last): a parallel group's other steps are stalled too.


@pytest.mark.asyncio
async def test_stall_cancel_resets_every_in_progress_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    sessions = _make_mock_sessions()
    sessions.reset = AsyncMock()
    runner = TaskRunner(sessions=sessions, auto_test=False)
    runner._notify = AsyncMock()  # type: ignore[method-assign]
    run = TaskRun(task_id="r1", spec_path="/t.md", spec_content="s", status="running")
    run.tasks = [
        Step(index=1, title="a", description="d", status=StepStatus.IN_PROGRESS),
        Step(index=2, title="b", description="d", status=StepStatus.IN_PROGRESS),
        Step(index=3, title="c", description="d", status=StepStatus.PASSED),
    ]
    run.current_task = 2
    run.started_at = time.time()
    run.last_task_time = time.time() - _STALL_CANCEL_TIMEOUT - 60

    await _run_watchdog(monkeypatch, runner, run, ticks=1)

    reset_keys = {call.args[0] for call in sessions.reset.await_args_list}
    assert reset_keys == {"taskrunner:r1:task1", "taskrunner:r1:task2"}
