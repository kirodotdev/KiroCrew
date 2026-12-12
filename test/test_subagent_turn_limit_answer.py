"""A sub-agent close to its turn limit is told so inside the running turn.

A model that gathers with tool calls and writes its answer at the end loses that answer
when its tool budget runs out first: the limit refuses the next call and ends the run
(``limit_bail``). Before that, on a harness whose steer reaches the running turn, the run
steers one notice into the turn, ahead of the approval of the call after which three calls
remain. The fake model below reads a steer the way kiro-cli folds one in: at its next
inference, inside the same prompt. All in-process against a fake provider; nothing reaches
a network.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_helpers import _mock_sessions

from kiro_crew.acp.types import AcpPromptStats
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hooks import TOOL_ALLOW, ToolHookResult
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMEvent,
)
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import limit_bail
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

AGENT_ID = "turncap1"
_SETTLE_SECS = default_timeout()
_TURN_LIMIT = 5
#: The own call the warning goes with: after it, three calls remain.
_WARNED_CALL = 2
_ANSWER = "Found 12 matches in 4 files."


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


class _GatheringModel:
    """Calls one tool per inference until a steer reaches it, then writes its answer.

    With *heeds* False it ignores the steer. After a refused call it writes nothing more
    and ends on the run's cancel, as a backend does.
    """

    def __init__(self, provider: MagicMock, *, heeds: bool) -> None:
        self.provider = provider
        self.heeds = heeds
        self.log: list[str] = []
        self.steers: list[str] = []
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

    async def steer(self, message: str, *, origin: str = "") -> bool:
        self.log.append("steer")
        self.steers.append(message)
        return True

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        self.log.append("cancel")
        self._cancelled.set()
        return "acked"

    async def stream(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        self.log.append("prompt")
        self.provider.last_prompt_stats = AcpPromptStats()
        request_id = 0
        while not (self.heeds and self.steers):
            request_id += 1
            yield _request(request_id)
            await asyncio.wait_for(self._answer_of(request_id).wait(), _SETTLE_SECS)
            if request_id in self._rejected:
                # The limit refused the call; the run cancels the prompt next.
                await asyncio.wait_for(self._cancelled.wait(), _SETTLE_SECS)
                yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")
                return
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _manager_and_run(
    *, steers_into_turn: bool, heeds: bool = True
) -> tuple[SubagentManager, SubagentInfo, _GatheringModel, MagicMock]:
    provider = MagicMock()
    provider.context_usage_pct = lambda: 0.0
    provider.last_prompt_stats = AcpPromptStats()
    provider.last_infra_error = None
    provider.supports_steer = steers_into_turn
    provider.supports_refusal_steer = steers_into_turn
    model = _GatheringModel(provider, heeds=heeds)
    provider.stream = MagicMock(side_effect=lambda *a, **kw: model.stream())
    provider.approve_tool = AsyncMock(side_effect=model.approve_tool)
    provider.reject_tool = AsyncMock(side_effect=model.reject_tool)
    provider.steer = AsyncMock(side_effect=model.steer)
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
        default_turn_limit=_TURN_LIMIT,
        on_event=AsyncMock(),
        on_done=AsyncMock(),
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


async def _run(manager: SubagentManager, info: SubagentInfo) -> None:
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
        stack.enter_context(patch.object(manager, "_write_tombstone"))
        await asyncio.wait_for(manager._run_inner(info, f"subagent:{AGENT_ID}"), _SETTLE_SECS)
        await asyncio.wait_for(asyncio.gather(*manager._report_tasks), _SETTLE_SECS)


@pytest.mark.asyncio
async def test_the_notice_lands_before_the_limit_and_the_model_answers_in_the_same_prompt():
    manager, info, model, provider = _manager_and_run(steers_into_turn=True)
    await _run(manager, info)

    assert model.log == [
        "prompt",
        "approve:1",
        "steer",
        "approve:2",
    ], "the notice goes in ahead of the approval of the warned call, and no call is cut"
    assert model.steers == [limit_bail.turn_limit_warning(_WARNED_CALL, _TURN_LIMIT)]
    assert "limited to 5 tool calls" in model.steers[0]
    assert "3 more tool calls" in model.steers[0]
    assert provider.stream.call_count == 1, "the notice adds no prompt"
    assert info.result == _ANSWER
    assert not info.error


@pytest.mark.asyncio
async def test_a_model_that_ignores_the_notice_still_stops_at_the_limit_with_one_prompt():
    manager, info, model, provider = _manager_and_run(steers_into_turn=True, heeds=False)
    await _run(manager, info)

    assert model.log == [
        "prompt",
        "approve:1",
        "steer",
        *(f"approve:{n}" for n in range(2, _TURN_LIMIT + 1)),
        f"reject:{_TURN_LIMIT + 1}",
        "cancel",
    ], "one notice, then the limit ends the run as before"
    assert provider.stream.call_count == 1, "no prompt after the limit"
    assert info.error == f"turn_limit:{_TURN_LIMIT}"


@pytest.mark.asyncio
async def test_a_harness_whose_steer_does_not_reach_the_turn_gets_no_notice():
    manager, info, model, provider = _manager_and_run(steers_into_turn=False)
    await _run(manager, info)

    provider.steer.assert_not_awaited()
    assert model.log[-2:] == [f"reject:{_TURN_LIMIT + 1}", "cancel"]
    assert info.error == f"turn_limit:{_TURN_LIMIT}"
    assert info.result == "_Partial output._"


@pytest.mark.parametrize(
    "turn_limit, warned_call, left",
    [
        (1000, 997, "3 more tool calls"),
        (3, 1, "2 more tool calls"),
        (2, 1, "1 more tool call."),
        (1, 1, "limited to 1 tool call. After the call you just made, it can make no more"),
    ],
)
def test_the_warning_goes_with_one_call_only(turn_limit, warned_call, left):
    warning = limit_bail.turn_limit_warning
    notices = [warning(turns, turn_limit) for turns in range(1, turn_limit + 2)]
    assert [n for n, notice in enumerate(notices, start=1) if notice] == [warned_call]
    assert left in notices[warned_call - 1]
