"""A sub-agent close to its turn limit is told so inside the running turn.

A model that gathers with tool calls and writes its answer at the end loses that answer
when its tool budget runs out first: the limit refuses the next call and ends the run
(``limit_bail``). Before that, on a harness whose steer reaches the running turn, the run
steers one notice into the turn, ahead of the approval of the call after which three calls
remain. The fake model below reads a steer the way kiro-cli folds one in: at its next
inference, inside the same prompt. The limit counts the calls that need approval, so a
call that raises two requests on its one id is one of them. All in-process against a fake provider; nothing
reaches a network.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_helpers import _mock_sessions

from kiro_crew.acp._dispatch_parts.tool_call_provenance import MAX_ACTIVE_TOOL_CALLS
from kiro_crew.acp.types import AcpPromptStats
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hook_runtime.script_hooks import ScriptHookResult
from kiro_crew.hooks import TOOL_ALLOW, ToolHookResult
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_RESULT,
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
    *, steers_into_turn: bool, heeds: bool = True, model_cls: type[_GatheringModel] | None = None
) -> tuple[SubagentManager, SubagentInfo, _GatheringModel, MagicMock]:
    provider = MagicMock()
    provider.context_usage_pct = lambda: 0.0
    provider.last_prompt_stats = AcpPromptStats()
    provider.last_infra_error = None
    provider.supports_steer = steers_into_turn
    provider.supports_refusal_steer = steers_into_turn
    model = (model_cls or _GatheringModel)(provider, heeds=heeds)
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


class _CwdAskingModel(_GatheringModel):
    """Raises two requests for each call, on the call's one id, as KAS does for an
    ``execute_bash`` call that passes ``cwd``: the command, then "List Directory".
    Each call then ends on its terminal result, and the last call reuses the first
    call's id, as a model that numbers its calls itself can."""

    async def stream(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        self.log.append("prompt")
        self.provider.last_prompt_stats = AcpPromptStats()
        for call in range(1, _TURN_LIMIT + 2):
            call_id = f"run_command_call_{1 if call == _TURN_LIMIT + 1 else call}"
            for ask, title in ((1, f"echo step {call}"), (2, "List Directory")):
                request_id = call * 10 + ask
                yield LLMEvent(
                    kind=EVENT_PERMISSION_REQUEST,
                    title=title,
                    request_id=request_id,
                    tool_call_id=call_id,
                    tool_name="execute_bash",
                )
                await asyncio.wait_for(self._answer_of(request_id).wait(), _SETTLE_SECS)
                if request_id in self._rejected:
                    await asyncio.wait_for(self._cancelled.wait(), _SETTLE_SECS)
                    yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="cancelled")
                    return
            yield LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id=call_id, tool_status="completed")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_call_that_asks_twice_is_one_tool_call_of_the_limit():
    manager, info, model, _provider = _manager_and_run(
        steers_into_turn=True, heeds=False, model_cls=_CwdAskingModel
    )
    await _run(manager, info)

    answers = [entry for entry in model.log if entry.startswith(("approve", "reject"))]
    assert answers == [
        *(f"approve:{call * 10 + ask}" for call in range(1, _TURN_LIMIT + 1) for ask in (1, 2)),
        f"reject:{(_TURN_LIMIT + 1) * 10 + 1}",
    ], "both requests of each of the five calls run; the sixth, on a finished call's id, is cut"
    assert model.steers == [limit_bail.turn_limit_warning(_WARNED_CALL, _TURN_LIMIT)]
    assert (
        model.log[model.log.index("steer") + 1] == "approve:21"
    ), "the notice goes with the warned call's first request only"
    assert info.error == f"turn_limit:{_TURN_LIMIT}"


class _ChildFinishesBetweenAsksModel(_GatheringModel):
    """Asks for its own call, then a native child's call on the same id finishes, then
    the own call asks a second time on that id, as KAS does for ``cwd``."""

    async def stream(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        self.log.append("prompt")
        self.provider.last_prompt_stats = AcpPromptStats()
        for request_id, title in ((1, "echo step 1"), (2, "List Directory")):
            yield LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title=title,
                request_id=request_id,
                tool_call_id="call_0",
                tool_name="execute_bash",
            )
            await asyncio.wait_for(self._answer_of(request_id).wait(), _SETTLE_SECS)
            if request_id == 1:
                yield LLMEvent(
                    kind=EVENT_TOOL_RESULT,
                    tool_call_id="call_0",
                    tool_status="completed",
                    sub_session_id="child-session",
                )
        yield LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id="call_0", tool_status="completed")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_child_call_that_ends_on_the_same_id_leaves_the_own_call_open():
    manager, info, model, _provider = _manager_and_run(
        steers_into_turn=True, heeds=False, model_cls=_ChildFinishesBetweenAsksModel
    )
    await _run(manager, info)

    assert model.log == ["prompt", "approve:1", "approve:2"]
    assert info.turns == 1, "the own call's second ask adds no turn"
    assert info.result == _ANSWER
    assert not info.error


class _IdAcrossPromptsModel(_GatheringModel):
    """Asks for one call per prompt on the same id. The first prompt ends with that
    call still open (no terminal result); a Stop hook continues the run into a
    second prompt, whose own call reuses the id, as a harness that numbers calls per
    response does."""

    async def stream(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        self.log.append("prompt")
        prompt = self.log.count("prompt")
        self.provider.last_prompt_stats = AcpPromptStats()
        yield LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=f"echo prompt {prompt}",
            request_id=prompt,
            tool_call_id="call_0",
            tool_name="execute_bash",
        )
        await asyncio.wait_for(self._answer_of(prompt).wait(), _SETTLE_SECS)
        if prompt == 2:
            yield LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id="call_0", tool_status="completed")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_new_prompt_counts_a_call_that_reuses_an_open_id_from_the_last_one():
    manager, info, model, _provider = _manager_and_run(
        steers_into_turn=True, heeds=False, model_cls=_IdAcrossPromptsModel
    )
    blocks = [
        [
            ScriptHookResult(
                hook_id="gate",
                hook_name="gate",
                event="Stop",
                stdout=json.dumps({"decision": "block", "reason": "run it once more"}),
                exit_code=0,
            )
        ]
    ]

    async def _fire(event, *_a, **_kw):  # type: ignore[no-untyped-def]
        return blocks.pop(0) if event == "Stop" and blocks else []

    manager.hook_store = MagicMock()
    manager.hook_store.fire = AsyncMock(side_effect=_fire)
    await _run(manager, info)

    assert [entry for entry in model.log if entry != "steer"] == [
        "prompt",
        "approve:1",
        "prompt",
        "approve:2",
    ]
    assert info.turns == 2, "the second prompt's call is a new call, not the first one's repeat"
    assert not info.error


async def _count(calls: limit_bail.OwnCalls, info: SimpleNamespace, *call_ids: str) -> int:
    for call_id in call_ids:
        info.turns = await calls.count(
            None, info, info.turns, 0, LLMEvent(kind=EVENT_PERMISSION_REQUEST, tool_call_id=call_id)
        )
    return info.turns


@pytest.mark.asyncio
async def test_a_kept_call_id_is_forgotten_when_its_call_ends_or_a_prompt_begins():
    calls, info = limit_bail.OwnCalls(), SimpleNamespace(id=AGENT_ID, turns=0, _late_approvals=None)
    assert await _count(calls, info, "a", "a", "b", "", "") == 4, "an id-less ask counts alone"
    calls.finished("a")
    assert await _count(calls, info, "a", "b") == 5, "a finished call's id counts again"
    calls.clear()
    assert await _count(calls, info, "a", "b") == 7, "a new prompt counts every id again"


@pytest.mark.asyncio
async def test_only_the_second_ask_on_one_open_call_is_free():
    calls, info = limit_bail.OwnCalls(), SimpleNamespace(id=AGENT_ID, turns=0, _late_approvals=None)
    assert await _count(calls, info, "a", "a") == 1, "ask 1 counts the call, ask 2 is free"
    assert await _count(calls, info, "a") == 2, "ask 3 on the same id counts"
    assert await _count(calls, info, "a") == 3, "and so does every ask after it"
    calls.finished("a")
    assert await _count(calls, info, "a", "a") == 4, "a finished call's id starts over"


@pytest.mark.asyncio
async def test_the_first_eviction_in_a_prompt_logs_one_warning_naming_the_run(caplog):
    calls, info = limit_bail.OwnCalls(), SimpleNamespace(id=AGENT_ID, turns=0, _late_approvals=None)

    def evictions() -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.name == "kiro_crew.subagent"
            and "may now cost another turn" in record.getMessage()
        ]

    with caplog.at_level(logging.WARNING, logger="kiro_crew.subagent"):
        await _count(calls, info, *(f"a{n}" for n in range(MAX_ACTIVE_TOOL_CALLS)))
        assert evictions() == [], "the set is full, nothing evicted yet"
        await _count(calls, info, "first-past", "second-past")
        assert [AGENT_ID in message for message in evictions()] == [True], "one per prompt"
        calls.clear()
        await _count(calls, info, *(f"b{n}" for n in range(MAX_ACTIVE_TOOL_CALLS + 1)))
        assert len(evictions()) == 2, "a new prompt warns again"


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
