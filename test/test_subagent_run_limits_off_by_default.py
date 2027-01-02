"""A sub-agent run has no tool-call or wall-clock limit unless one is set, and a credit budget.

The old defaults cut every run at 1000 tool calls and at three hours, whatever the run was
doing. With both at 0 a run goes on for as long as it works, and the one bound left on a run
that never finishes is ``agent.subagent_max_credits``, checked at the run's own tool calls
(``limit_bail.limit_reached``). A fake provider drives the real run loop; nothing reaches a
network. The unit tests pin the pure helpers the loop calls.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_helpers import _mock_ctx_builder, _mock_sessions

from kiro_crew.acp.types import AcpPromptStats
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hooks import TOOL_ALLOW, ToolHookResult
from kiro_crew.platform_compat import awake_now
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import limit_bail, turn_support
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

AGENT_ID = "nolimit1"
_SETTLE_SECS = default_timeout()
_ANSWER = "Done."
#: One past the tool-call limit the old default put on every run.
_PAST_THE_OLD_DEFAULT = 1001


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


@pytest.fixture(autouse=True)
def _pinned_data_home(tmp_path, _floor_monkeypatch):
    for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
        path = tmp_path / sub
        path.mkdir()
        _floor_monkeypatch.setenv(var, str(path))


def _request(request_id: int) -> LLMEvent:
    command = f"grep -rn needle part{request_id}"
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=command,
        request_id=request_id,
        tool_name="execute_bash",
        is_shell=True,
        shell_classified=True,
        raw_params_trusted=True,
        raw_tool_params={"command": command},
    )


class _WorkingModel:
    """Makes *calls* tool calls, spending *credits_per_call* before each, then answers.

    A refused call ends the prompt on the run's cancel, as a backend does.
    """

    def __init__(
        self, provider: MagicMock, *, calls: int, credits_per_call: float, auto: bool = False
    ) -> None:
        self.provider = provider
        #: Tools the engine runs itself surface as tool_call frames, never as requests.
        self.auto = auto
        self.calls = calls
        self.credits_per_call = credits_per_call
        self.log: list[str] = []
        self._cancelled = asyncio.Event()
        self._answered: dict[int, asyncio.Event] = {}
        self._rejected: set[int] = set()

    def _answer_of(self, request_id: object) -> asyncio.Event:
        return self._answered.setdefault(int(request_id), asyncio.Event())  # type: ignore[call-overload]

    async def approve_tool(self, request_id: object, **_kw: object) -> bool:
        self.log.append(f"approve:{request_id}")
        self._answer_of(request_id).set()
        return True

    async def reject_tool(self, request_id: object, **_kw: object) -> None:
        self.log.append(f"reject:{request_id}")
        self._rejected.add(int(request_id))  # type: ignore[call-overload]
        self._answer_of(request_id).set()

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        self.log.append("cancel")
        self._cancelled.set()
        return "acked"

    async def stream(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        self.log.append("prompt")
        stats = AcpPromptStats()
        self.provider.last_prompt_stats = stats
        for request_id in range(1, self.calls + 1):
            stats.credits += self.credits_per_call
            if self.auto:
                call = f"call-{request_id}"
                yield LLMEvent(
                    kind=EVENT_TOOL_CALL, title=f"read part{request_id}", tool_call_id=call
                )
                self.log.append(f"ran:{request_id}")
                yield LLMEvent(
                    kind=EVENT_TOOL_RESULT, tool_call_id=call, tool_final=True, tool_output="ok"
                )
                if self._cancelled.is_set():
                    yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")
                    return
                continue
            yield _request(request_id)
            await asyncio.wait_for(self._answer_of(request_id).wait(), _SETTLE_SECS)
            if request_id in self._rejected:
                await asyncio.wait_for(self._cancelled.wait(), _SETTLE_SECS)
                yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")
                return
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _manager_and_run(
    *, calls: int, credits_per_call: float = 0.0, auto: bool = False, **limits: float
) -> tuple[SubagentManager, SubagentInfo, _WorkingModel, MagicMock]:
    provider = MagicMock()
    provider.context_usage_pct = lambda: 0.0
    provider.last_prompt_stats = AcpPromptStats()
    provider.last_infra_error = None
    provider.supports_steer = True
    provider.supports_refusal_steer = True
    model = _WorkingModel(provider, calls=calls, credits_per_call=credits_per_call, auto=auto)
    provider.stream = MagicMock(side_effect=lambda *a, **kw: model.stream())
    provider.approve_tool = AsyncMock(side_effect=model.approve_tool)
    provider.reject_tool = AsyncMock(side_effect=model.reject_tool)
    provider.steer = AsyncMock(return_value=True)
    provider.cancel = AsyncMock(side_effect=model.cancel)

    sessions = _mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.get_approval_policy = MagicMock(return_value="auto")
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("msg", None))
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=TOOL_ALLOW))
    ctx.hooks.auto_approve_subagent_spawn = True
    manager = SubagentManager(
        sessions=sessions,
        ctx_builder=ctx,
        on_event=AsyncMock(),
        on_done=AsyncMock(),
        **limits,  # type: ignore[arg-type]
    )
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id=AGENT_ID,
        task="find every needle",
        parent_session_key="dashboard:chat-7",
    )
    manager._agents[AGENT_ID] = info
    manager._log_spawned(info)
    return manager, info, model, provider


async def _run(manager: SubagentManager, info: SubagentInfo) -> MagicMock:
    with ExitStack() as stack:
        stack.enter_context(patch("kiro_crew.subagent.Stats", MagicMock()))
        stack.enter_context(patch("kiro_crew.subagent.sel", MagicMock()))
        stack.enter_context(
            patch("kiro_crew.dashboard.handlers.usage.persist_token_record_async", AsyncMock())
        )
        stack.enter_context(
            patch(
                "kiro_crew.dashboard.handlers.usage.read_context_tokens",
                MagicMock(return_value=(0, 0)),
            )
        )
        tombstone = stack.enter_context(patch.object(manager, "_write_tombstone"))
        await asyncio.wait_for(manager._run_inner(info, f"subagent:{AGENT_ID}"), _SETTLE_SECS)
        await asyncio.wait_for(asyncio.gather(*manager._report_tasks), _SETTLE_SECS)
    return tombstone


def test_a_manager_with_no_configuration_has_no_turn_limit_and_no_deadline() -> None:
    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=None)
    assert manager._default_turn_limit == 0
    assert manager._default_timeout == 0
    assert manager._default_max_credits == 5000.0
    assert manager._effective_turn_limit(SubagentInfo(id="x", task="t")) == 0


def test_the_gateway_builds_its_manager_with_no_turn_limit(tmp_path, monkeypatch) -> None:
    """A spawn with no explicit limit ignores the retired value on gateway startup."""
    from kiro_crew.config import loader
    from kiro_crew.recovery import ladder
    from kiro_crew.slack.gateway import GatewayOrchestrator

    cfgp = tmp_path / "config.json"
    cfgp.write_text(
        '{"agent":{"subagent_max_turns":200,"task_queue_enabled":false}}', encoding="utf-8"
    )
    monkeypatch.setattr(loader, "config_path", lambda: cfgp)
    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(loader, "config_local_path", lambda: tmp_path / "config.local.json")
    monkeypatch.setattr(ladder, "configure_default_ladder", lambda cfg: None)
    monkeypatch.setattr(SubagentManager, "start_reaper", lambda self: None)

    gateway = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gateway._cfg = loader.KiroCrewConfig.load()
    gateway.sessions = _mock_sessions()
    gateway.ctx_builder = _mock_ctx_builder()
    gateway._init_subagents()

    spawn = SubagentInfo(id="x", task="t", started=0.0)
    assert gateway.subagent_mgr._effective_turn_limit(spawn) == 0


@pytest.mark.parametrize("stored", [0, 100, 200, 1000])
def test_a_stored_turn_limit_never_reaches_the_manager(tmp_path, monkeypatch, stored) -> None:
    """Whatever ``agent.subagent_max_turns`` the file holds, loading and applying the
    config leaves a gateway-built manager with no turn limit."""
    import json

    from kiro_crew.config import loader as L
    from kiro_crew.config.loader import KiroCrewConfig

    cfgp = tmp_path / "config.json"
    cfgp.write_text(json.dumps({"agent": {"subagent_max_turns": stored}}), encoding="utf-8")
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    cfg = KiroCrewConfig.load()

    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=None)
    manager.apply_limits(cfg, max_concurrent=4)
    assert manager._default_turn_limit == 0
    assert manager._effective_turn_limit(SubagentInfo(id="x", task="t")) == 0


@pytest.mark.asyncio
async def test_a_run_goes_past_the_old_turn_default_and_finishes_on_its_own() -> None:
    manager, info, model, provider = _manager_and_run(
        calls=_PAST_THE_OLD_DEFAULT, default_turn_limit=0, default_max_credits=0.0
    )
    await _run(manager, info)

    assert not info.error
    assert info.turns == _PAST_THE_OLD_DEFAULT
    assert info.result == _ANSWER
    assert "cancel" not in model.log
    assert provider.stream.call_count == 1
    provider.steer.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_that_spends_past_its_credit_budget_stops_with_its_partial_kept() -> None:
    manager, info, model, provider = _manager_and_run(
        calls=10, credits_per_call=3.0, default_turn_limit=0, default_max_credits=10.0
    )
    tombstone = await _run(manager, info)

    # 3, 6 and 9 credits are under the budget; the fourth call has spent 12.
    assert model.log == [
        "prompt",
        "approve:1",
        "approve:2",
        "approve:3",
        "reject:4",
        "cancel",
    ]
    assert info.error == "credit_limit:10"
    assert info.turns == 4
    assert provider.stream.call_count == 1, "no prompt after the budget"
    assert "credit_limit" in str(tombstone.call_args_list)


@pytest.mark.asyncio
async def test_an_auto_allowed_tool_run_stops_at_its_credit_budget() -> None:
    manager, info, model, provider = _manager_and_run(
        calls=10, credits_per_call=3.0, auto=True, default_turn_limit=0, default_max_credits=10.0
    )
    await _run(manager, info)

    assert info.error == "credit_limit:10"
    # 3, 6 and 9 credits are under the budget. The fourth call has spent 12: it was
    # already dispatched, so it returns (and its hooks run) before the run ends.
    assert model.log == ["prompt", "ran:1", "ran:2", "ran:3", "ran:4", "cancel"]
    assert provider.stream.call_count == 1


@pytest.mark.asyncio
async def test_a_stop_hook_continuation_does_not_open_a_prompt_past_the_budget() -> None:
    manager = MagicMock()
    manager._default_max_credits = 10.0
    manager._completion_keep = "tail"
    manager._completion_keep_chars = 1000
    manager._write_tombstone_off_loop = AsyncMock()
    info = SubagentInfo(id="x", task="t")
    usage = MagicMock()

    bailed = [False]

    usage.live_credits.return_value = 9.0
    assert await limit_bail.over_budget(manager, info, usage, "so far", bailed) is False
    manager._write_tombstone_off_loop.assert_not_awaited()
    assert bailed == [False]

    usage.live_credits.return_value = 12.0
    with patch("kiro_crew.subagent.Stats", MagicMock()):
        parts = turn_support.Parts()
        parts.ends = [3]
        assert await parts.over_budget(manager, info, usage, "so.Far.", bailed) is True
    assert (info.error, info.done, info.result) == ("credit_limit:10", True, "so.\n\nFar.")
    assert bailed == [True], "the run loop writes no second ending"
    manager._write_tombstone_off_loop.assert_awaited_once_with(info, "credit_limit")


@pytest.mark.parametrize("owner", ["user_stopped", "_reap_started", "reaped", "done", "error"])
@pytest.mark.asyncio
async def test_a_crossed_budget_never_replaces_an_ending_that_is_already_owned(owner) -> None:
    """A Stop stamps the run before its teardown cancels the task, and a failed child
    stamps its parent's error before its cancel lands, so the run can still reach a
    limit check: that ending stands, with no limit failure written over it."""
    manager = MagicMock()
    manager._default_max_credits = 10.0
    manager._write_tombstone_off_loop = AsyncMock()
    usage = MagicMock()
    usage.live_credits.return_value = 12.0
    end_prompt = AsyncMock()
    info = SubagentInfo(id="x", task="t")
    stamped = "child_failed:c1" if owner == "error" else ""
    setattr(info, owner, stamped or True)
    bailed = [False]

    # Every limit ending goes through one writer, and none names itself as the reason
    # a request is refused once a stop owns the run.
    assert limit_bail.limit_reached(manager, 6, 5, usage, info) == (None, "")
    assert limit_bail.mark_limit_ended(manager, info, "so far", "turn_limit:5") is False
    assert await limit_bail.end_if_spent(manager, info, usage, "so far", end_prompt) is False
    assert await limit_bail.over_budget(manager, info, usage, "so far", bailed) is False

    assert info.error == stamped and bailed == [False]
    end_prompt.assert_not_awaited()
    manager._write_tombstone_off_loop.assert_not_awaited()
    manager.arm_report_in_flight.assert_not_called()


@pytest.mark.parametrize("child", [False, True], ids=["own-credit-limit", "child-escalation-limit"])
@pytest.mark.asyncio
async def test_stop_keeps_recovered_partial_during_limit_rejection(child: bool) -> None:
    manager, info, model, provider = _manager_and_run(
        calls=1, default_max_credits=0 if child else 1
    )
    info.streaming_text = "first attempt's partial"

    async def stream(*args, **kwargs):
        provider.last_prompt_stats = AcpPromptStats(credits=2.0)
        event = _request(1)
        if child:
            event.sub_session_id = "child-session"
        yield event

    async def stop_during_reject(request_id, **kwargs):
        await model.reject_tool(request_id, **kwargs)
        info.user_stopped = True
        info.result = info.streaming_text

    provider.stream.side_effect = stream
    provider.reject_tool.side_effect = stop_during_reject
    with patch.object(limit_bail, "child_escalation_limit", return_value=0):
        tombstone = await _run(manager, info)

    assert model.log == ["reject:1"]
    assert info.result == "first attempt's partial"
    assert not info.error and not info.done
    assert info.credits == 2.0
    tombstone.assert_not_called()


@pytest.mark.asyncio
async def test_a_recovery_of_an_over_budget_record_opens_no_prompt() -> None:
    """A recovery starts the same record again with the credits its first attempt spent,
    so the check before its first prompt ends it and keeps what that attempt streamed."""
    manager, info, model, provider = _manager_and_run(
        calls=3, credits_per_call=1.0, default_turn_limit=0, default_max_credits=10.0
    )
    info.credits = 12.0
    info.streaming_text = "what the first attempt wrote"

    await _run(manager, info)

    assert info.error == "credit_limit:10"
    assert info.result == "what the first attempt wrote"
    assert model.log == [], "no prompt was sent"
    assert provider.stream.call_count == 0


def test_a_limit_ending_keeps_the_partial_and_the_prompt_has_a_finite_deadline() -> None:
    manager = MagicMock()
    info = SubagentInfo(id="x", task="t")

    with patch("kiro_crew.subagent.Stats", MagicMock()):
        assert limit_bail.mark_limit_ended(manager, info, "", "credit_limit:10") is True

    assert (info.result, info.error, info.done) == ("_Partial output._", "credit_limit:10", True)
    manager.arm_report_in_flight.assert_called_once_with(info)
    assert 0 < limit_bail.NO_DEADLINE_SECS < float("inf")


@pytest.mark.asyncio
async def test_a_credit_budget_of_zero_is_off() -> None:
    manager, info, model, _provider = _manager_and_run(
        calls=10, credits_per_call=3.0, default_turn_limit=0, default_max_credits=0.0
    )
    await _run(manager, info)

    assert not info.error
    assert info.result == _ANSWER
    assert "cancel" not in model.log


@pytest.mark.parametrize(
    ("turns", "turn_limit", "credit_limit", "credits", "cause", "error"),
    [
        (5, 0, 0.0, 9e9, None, ""),
        (5, 5, 0.0, 0.0, None, ""),
        (6, 5, 0.0, 0.0, "turn_limit", "turn_limit:5"),
        (1, 0, 10.0, 10.0, None, ""),
        (1, 0, 10.0, 10.5, "credit_limit", "credit_limit:10"),
        (1, 0, 2.5, 3.0, "credit_limit", "credit_limit:2.5"),
        (6, 5, 10.0, 11.0, "turn_limit", "turn_limit:5"),
    ],
)
def test_limit_reached_names_the_limit_a_run_crossed(
    turns, turn_limit, credit_limit, credits, cause, error
) -> None:
    manager = MagicMock()
    manager._default_max_credits = credit_limit
    usage = MagicMock()
    usage.live_credits.return_value = credits

    assert limit_bail.limit_reached(manager, turns, turn_limit, usage) == (cause, error)


def test_the_credits_are_not_read_when_there_is_no_budget() -> None:
    manager = MagicMock()
    manager._default_max_credits = 0.0
    usage = MagicMock()

    limit_bail.limit_reached(manager, 3, 0, usage)

    usage.live_credits.assert_not_called()


@pytest.mark.parametrize(
    ("turn_limit", "bound"),
    # A turn limit above 1000 does not raise this separate bound past 3000.
    [(0, 3000), (5, 60), (20, 60), (100, 300), (1000, 3000), (2000, 3000), (10**6, 3000)],
)
def test_child_requests_stay_bounded_with_or_without_a_turn_limit(turn_limit, bound) -> None:
    assert limit_bail.child_escalation_limit(turn_limit) == bound


def test_a_run_with_no_turn_limit_is_never_warned_it_is_near_one() -> None:
    assert [limit_bail.turn_limit_warning(turns, 0) for turns in range(0, 6)] == [""] * 6


# ── the reaper and a run's deadline ──────────────────────────────────────────


def _reaped_manager(**kwargs: float) -> SubagentManager:
    manager = SubagentManager(
        sessions=_mock_sessions(),
        ctx_builder=_mock_ctx_builder(),
        is_yolo=lambda: True,
        **kwargs,  # type: ignore[arg-type]
    )
    manager._fire_event = AsyncMock()  # type: ignore[method-assign]
    manager._force_reap = AsyncMock()  # type: ignore[method-assign]
    return manager


def _executing(run_id: str, elapsed_secs: float) -> SubagentInfo:
    info = SubagentInfo(id=run_id, task="build the thing", agent="worker")
    info.turns = 1
    info.last_activity = time.time()
    info._exec_started_mono = awake_now() - elapsed_secs
    return info


async def _one_reaper_sweep(manager: SubagentManager) -> None:
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch(
            "asyncio.sleep",  # flake-ok: the loop's one exit; nothing here waits on a clock
            AsyncMock(side_effect=[None, asyncio.CancelledError]),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await manager._reaper_loop()


@pytest.mark.asyncio
async def test_a_run_with_no_deadline_is_never_reaped_by_the_clock() -> None:
    manager = _reaped_manager(default_timeout=0)
    info = _executing("a1b2c3d4", 10 * 24 * 3600)
    manager._agents[info.id] = info

    await _one_reaper_sweep(manager)

    manager._force_reap.assert_not_awaited()
    assert info.done is False


@pytest.mark.asyncio
async def test_a_run_that_captured_no_deadline_keeps_none_after_a_reload() -> None:
    """A captured 0 is the run's own answer: a deadline set later is for the next run,
    also between the two attempts of a recovery, where the execution clock is cleared."""
    manager = _reaped_manager(default_timeout=60)  # flake-ok: compared, not waited on
    started = _executing("a1b2c3d4", 7200)
    started._deadline_captured = True
    between_attempts = SubagentInfo(id="b2c3d4e5", task="build the thing", agent="worker")
    between_attempts.turns = 1
    between_attempts.last_activity = time.time()
    between_attempts._deadline_captured = True
    between_attempts._started_mono = awake_now() - 7200
    for info in (started, between_attempts):
        manager._agents[info.id] = info

    await _one_reaper_sweep(manager)

    manager._force_reap.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_run_past_a_positive_deadline_is_still_reaped() -> None:
    manager = _reaped_manager(default_timeout=3600)  # flake-ok: compared, not waited on
    info = _executing("a1b2c3d4", 7200)
    manager._agents[info.id] = info

    await _one_reaper_sweep(manager)

    manager._force_reap.assert_awaited_once()
    assert manager._force_reap.await_args.args[1] is info
