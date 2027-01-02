"""Tests for the subagent startup watchdog (subagent.py).

A subagent wedged before its runtime starts (no pid) and before its first turn is reaped
after a short window with "Failed to start", not after the 1800s deadline with
"Reaped after 1800s [turn 0/100]". An agent awaiting spawn approval is never touched.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.providers.base import EVENT_COMPLETE
from kiro_crew.subagent import SubagentInfo, SubagentManager


def _make_manager(startup_timeout: int = 120) -> SubagentManager:
    return SubagentManager(
        sessions=MagicMock(),
        ctx_builder=MagicMock(),
        startup_timeout=startup_timeout,
    )


def _info(**overrides) -> SubagentInfo:
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    for k, v in overrides.items():
        setattr(info, k, v)
    return info


# ── _is_startup_stalled ──────────────────────────────────────────────


_NOW = 1_000.0


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        # Entered _run_inner 200s ago, never launched a runtime, never took a turn.
        pytest.param(
            {"_exec_started": _NOW - 200, "_pid": None, "turns": 0},
            True,
            id="test_stalled_true_when_execution_started_but_no_runtime_or_turn",
        ),
        # An agent awaiting spawn approval never entered _run_inner: with
        # ``_exec_started`` None it must never trip the watchdog, even though it
        # has been registered (``started``) far longer than the window.
        pytest.param(
            {"started": _NOW - 5_000, "_exec_started": None, "_pid": None, "turns": 0},
            False,
            id="test_stalled_false_when_awaiting_approval",
        ),
        # A runtime pid means startup is over; a slow first turn must not be reaped.
        pytest.param(
            {"_exec_started": _NOW - 600, "_pid": 4242, "turns": 0},
            False,
            id="test_stalled_false_when_runtime_launched",
        ),
        pytest.param(
            {
                "_exec_started": _NOW - 600,
                "_first_stream_started": _NOW - 590,
                "_pid": None,
                "turns": 0,
            },
            False,
            id="test_stalled_false_after_first_provider_stream_begins",
        ),
        pytest.param(
            {"_exec_started": _NOW - 600, "_pid": None, "turns": 1},
            False,
            id="test_stalled_false_when_a_turn_was_produced",
        ),
        pytest.param(
            {"_exec_started": _NOW - 30, "_pid": None, "turns": 0},
            False,
            id="test_stalled_false_within_startup_window",
        ),
    ],
)
def test_is_startup_stalled(overrides, expected):
    mgr = _make_manager(startup_timeout=120)
    assert mgr._is_startup_stalled(_info(**overrides), _NOW) is expected


@pytest.mark.asyncio
async def test_recovery_execution_resets_the_first_stream_marker():
    """A recovered run must be eligible for its own startup watchdog window."""
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent_persistence import create_agent_folder

    sessions = MagicMock()
    provider = AsyncMock()
    provider.start = AsyncMock()
    provider.shutdown = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.context_used_tokens = MagicMock(return_value=0)
    provider.context_window_tokens = MagicMock(return_value=0)

    async def stream(*_args, **_kwargs):
        yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn", runtime_global=False)

    provider.stream = MagicMock(side_effect=stream)
    marker_at_acquire: list[float | None] = []

    async def get_or_create(*_args, **_kwargs):
        marker_at_acquire.append(info._first_stream_started)
        return provider, True, False

    sessions.get_or_create = AsyncMock(side_effect=get_or_create)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.record_success = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="auto")
    sessions.has_session = MagicMock(return_value=True)
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("message", None))
    ctx.hooks.auto_approve_subagent_tools = False
    mgr = SubagentManager(sessions=sessions, ctx_builder=ctx)
    mgr._should_use_session_sharing = MagicMock(return_value=False)  # type: ignore[method-assign]
    info = _info(_first_stream_started=1.0, execution_context=execution_for_store(""))
    await asyncio.to_thread(create_agent_folder, info.id, execution_context=info.execution_context)

    await mgr._run_inner(info, "subagent:a1b2c3d4")

    assert marker_at_acquire == [None]


# ── _force_reap(reason="startup_timeout") ────────────────────────────


def _neuter_force_reap_collaborators(mgr: SubagentManager) -> None:
    mgr._sessions.reset = AsyncMock()
    mgr._sigkill_session = MagicMock()
    mgr._write_tombstone = MagicMock()
    mgr._record_cost = MagicMock()
    mgr._drain_queue = MagicMock()
    mgr._fire_event = AsyncMock()


@pytest.mark.asyncio
async def test_force_reap_startup_timeout_error_and_tombstone_cause():
    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    info = _info(_exec_started=1.0, _pid=None, turns=0)

    await mgr._force_reap("a1b2c3d4", info, 130.0, reason="startup_timeout")

    assert info.done is True
    assert "Failed to start within 120s" in info.error
    assert "exceeded" not in info.error  # not the generic deadline message
    mgr._write_tombstone.assert_called_once()
    assert mgr._write_tombstone.call_args.args[1] == "startup_timeout"


@pytest.mark.asyncio
async def test_force_reap_first_prompt_silence_names_the_launched_runtime():
    """A startup reap of a start whose runtime IS up must not claim that no
    runtime launched: it names the unanswered first prompt instead."""
    from kiro_crew.subagent_manager.monitoring import _FIRST_PROMPT_SILENT_SECS

    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    info = _info(_exec_started=1.0, _pid=4242, turns=0)

    await mgr._force_reap("a1b2c3d4", info, 400.0, reason="startup_timeout")

    assert info.error.startswith(
        f"Runtime launched but its first prompt got no answer within "
        f"{int(_FIRST_PROMPT_SILENT_SECS)}s"
    )
    assert "no runtime launched" not in info.error
    assert mgr._write_tombstone.call_args.args[1] == "startup_timeout"


class TestFirstPromptSilent:
    """``_is_first_prompt_silent``: runtime up, turn 0, no frame, clock still."""

    NOW = 10_000.0

    def _silent(self, **overrides):
        from kiro_crew.subagent_manager.monitoring import _FIRST_PROMPT_SILENT_SECS

        base = {
            "_exec_started": self.NOW - 900.0,
            "_pid": 4242,
            "turns": 0,
            "last_activity": self.NOW - _FIRST_PROMPT_SILENT_SECS - 1.0,
        }
        base.update(overrides)
        return _info(**base)

    def _check(self, info) -> bool:
        return _make_manager()._monitor._is_first_prompt_silent(info, self.NOW)

    def test_pid_set_no_stream_past_window_is_silent(self):
        assert self._check(self._silent()) is True

    def test_stream_started_is_not_silent(self):
        assert self._check(self._silent(_first_stream_started=self.NOW - 800.0)) is False

    def test_inside_window_is_not_silent(self):
        assert self._check(self._silent(last_activity=self.NOW - 60.0)) is False

    def test_a_slow_first_answer_is_not_silent_before_nine_minutes(self):
        """A model that reasons before it answers may send nothing for minutes, and
        the window is the same for every model: 539 s of silence is no wedge, 541 s is."""
        assert self._check(self._silent(last_activity=self.NOW - 301.0)) is False
        assert self._check(self._silent(last_activity=self.NOW - 539.0)) is False
        assert self._check(self._silent(last_activity=self.NOW - 541.0)) is True

    def test_the_window_ends_a_sweep_before_the_turns_stale_window(self):
        """At its stale window the turn's own watchdog cancels and re-sends a prompt that
        got no frame, and the completion that brings disarms this check: a first prompt
        no frame answers is reaped here first, with this error, one reaper sweep early."""
        from kiro_crew.acp.session_handle_watchdog import WatchdogSettings
        from kiro_crew.subagent_manager.monitoring import _FIRST_PROMPT_SILENT_SECS
        from kiro_crew.subagent_parts.run_limits import _REAPER_INTERVAL

        stale = WatchdogSettings().stale_window_secs
        assert _FIRST_PROMPT_SILENT_SECS + _REAPER_INTERVAL <= stale

    def test_no_pid_is_left_to_the_startup_watchdog(self):
        assert self._check(self._silent(_pid=None)) is False

    def test_a_turn_was_produced(self):
        assert self._check(self._silent(turns=1)) is False

    def test_recording_the_pid_restarts_the_window(self, monkeypatch):
        """A handshake longer than the window is not charged to it: the PID
        record restarts the clock, so the start is not silent right after it."""
        import kiro_crew.subagent as subagent_mod

        mgr = _make_manager()
        mgr._drain_queue = MagicMock()
        # Clock last moved at the gate grant, past the window: a long session/new.
        info = self._silent()
        assert mgr._monitor._is_first_prompt_silent(info, self.NOW) is True
        monkeypatch.setattr(
            subagent_mod, "time", SimpleNamespace(time=lambda: self.NOW, monotonic=lambda: 0.0)
        )

        mgr._note_startup_progress(info)

        assert info.last_activity == self.NOW
        assert mgr._monitor._is_first_prompt_silent(info, self.NOW) is False

    def test_queued_or_approval_parked_is_waiting_not_silent(self):
        assert self._check(self._silent(_gate_wait_started=self.NOW - 400.0)) is False
        assert self._check(self._silent(_awaiting_approval=True)) is False
        assert self._check(self._silent(_exec_started=None)) is False


@pytest.mark.asyncio
async def test_force_reap_start_queue_saturated_error_and_tombstone_cause():
    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    info = _info(_exec_started=1.0, _pid=None, turns=0)

    await mgr._force_reap("a1b2c3d4", info, 4_000.0, reason="start_queue_saturated")

    assert info.done is True
    assert info.error.startswith("Never started: start queues saturated")
    assert mgr._write_tombstone.call_args.args[1] == "start_queue_saturated"


@pytest.mark.asyncio
async def test_startup_reap_names_the_co_tenant_frames_it_received():
    """A start that received only another tenant's fanned-out traffic reads
    apart, in its reap record, from one whose stream stayed silent."""
    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    silent = _info(_exec_started=1.0, _pid=None, turns=0)
    crowded = _info(_exec_started=1.0, _pid=None, turns=0)
    crowded._startup_cotenant_frames = 7

    await mgr._force_reap("a1b2c3d4", silent, 130.0, reason="startup_timeout")
    await mgr._force_reap("e5f6a7b8", crowded, 130.0, reason="startup_timeout")

    assert "0 co-tenant frame(s) received, none addressed to this session" in silent.error
    assert "7 co-tenant frame(s) received, none addressed to this session" in crowded.error


@pytest.mark.asyncio
async def test_force_reap_default_reason_keeps_deadline_message():
    """Regression: the default (no-reason) reap message/cause are unchanged."""
    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    info = _info(_exec_started=1.0, _pid=None, turns=0)

    await mgr._force_reap("a1b2c3d4", info, 1810.0)

    assert info.done is True
    assert "Reaped after 1810s" in info.error
    assert mgr._write_tombstone.call_args.args[1] == "reaped"


@pytest.mark.asyncio
async def test_force_reap_approval_parked_reports_unanswered_spawn_approval():
    """An approval-parked run (never started) reaped by the wall clock must NOT
    be framed as an execution deadline it could not have reached.

    This exercises the default-reason wall-clock reaper path (no ``reason``),
    the exact path that produced the misleading
    ``Reaped after 1801s (exceeded 1800s deadline) [turn 0/100]`` message.
    """
    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    # turns==0, _pid is None, _exec_started is None: the run never began.
    info = _info(_awaiting_approval=True, _exec_started=None, _pid=None, turns=0)

    await mgr._force_reap("a1b2c3d4", info, 1801.0)

    assert info.done is True
    # Accurate cause: never-answered spawn approval, run never started.
    assert "awaiting" in info.error
    assert "spawn approval" in info.error
    assert "never started" in info.error
    # Must NOT blame an execution deadline the run could not have reached.
    assert "exceeded" not in info.error
    assert "deadline" not in info.error
    # Tombstone reason string is unchanged.
    assert mgr._write_tombstone.call_args.args[1] == "reaped"


@pytest.mark.asyncio
async def test_force_reap_midrun_tool_parked_keeps_deadline_message():
    """Proves the ``_exec_started is None`` conjunct is load-bearing.

    ``run.py`` sets ``_awaiting_approval`` for mid-run TOOL prompts too, but
    those runs already have ``_exec_started`` set. Such a run WAS running, so a
    reap must keep the generic deadline message and NOT be misreported as an
    unanswered spawn approval.
    """
    mgr = _make_manager(startup_timeout=120)
    _neuter_force_reap_collaborators(mgr)
    # _awaiting_approval True but execution already started (mid-run tool prompt).
    info = _info(_awaiting_approval=True, _exec_started=1.0, _pid=None, turns=1)

    await mgr._force_reap("a1b2c3d4", info, 1801.0)

    assert info.done is True
    assert "Reaped after 1801s" in info.error
    assert "exceeded" in info.error
    assert "deadline" in info.error
    # Did NOT enter the new approval-parked branch.
    assert "spawn approval" not in info.error
    assert mgr._write_tombstone.call_args.args[1] == "reaped"


# ── production wiring: the spawn-approval gate sets _awaiting_approval ──


@pytest.mark.asyncio
async def test_spawn_with_approval_marks_awaiting_flag_while_parked():
    """The spawn gate sets ``_awaiting_approval`` for the whole human approval wait.

    The tests above hand-set the flag, so only this one catches the gate not setting it.
    ``_exec_started is None`` at the wait is what tells "never started" from a mid-run prompt.
    """
    mgr = _make_manager(startup_timeout=120)

    seen: dict[str, object] = {}

    async def _approve(request_id, description, session_key):  # noqa: ANN001
        # Snapshot the flag/exec state at the moment the run is parked on the
        # approval — this is exactly the window in which the reaper fires.
        seen["awaiting"] = info._awaiting_approval
        seen["exec_started"] = info._exec_started
        seen["description"] = description
        return True

    mgr._on_spawn_approval = _approve
    # Neuter everything the approved path would do AFTER the wait — we only
    # care that the flag is set during the await and cleared after it.
    mgr._log_spawned = MagicMock()
    mgr._run = AsyncMock()

    info = _info(task="do a thing", parent_session_key="sess-1")
    assert info._awaiting_approval is False

    await mgr._spawn_with_approval(info)

    # During the human wait the run was flagged as awaiting approval and had
    # NOT begun execution.
    assert seen["awaiting"] is True
    assert seen["exec_started"] is None
    # The spawn_run(...) preview reached the approval callback: a quick check that
    # the flag was observed on the real wire, not on a stubbed-out one.
    assert "spawn_run(" in str(seen["description"])
    # The flag is a bounded human-wait window: cleared once the wait resolves,
    # regardless of outcome (finally), so it never leaks into execution.
    assert info._awaiting_approval is False
    mgr._run.assert_awaited_once()
