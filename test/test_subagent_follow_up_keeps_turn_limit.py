"""A ``spawn_steer(mode="follow_up")`` continuation runs under its run's own turn limit.

A Bot that spawned a worker with ``max_turns=2`` and then queued a follow-up correction
on it gets the follow-up run as "a normal new run" on the same conversation. The watcher
(``_deliver_followups``) dispatches it with the run's own ``max_turns``, as the restart
resume of the same conversation (``subagent_restart_resume``) and the dashboard retry
do, so the follow-up stays inside the budget its Bot set rather than the configured
default (``agent.subagent_max_turns``).

Driven in-process through the real ``follow_up_run``, its watcher, the continuation
prelude and the follow-up run's own ``_run_inner``; only the provider is doubled. The
test counts the tool requests the follow-up run approves and refuses.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import subagent_continuable_helpers
from subagent_continuable_helpers import _manager, _mock_sessions

from kiro_crew.acp.types import TurnUsage
from kiro_crew.hooks import TOOL_ALLOW, ToolHookResult
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.subagent import SubagentInfo
from kiro_crew.subagent_persistence import create_agent_folder, write_run_agent
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers

RUN_ID = "budgeted-run"
#: The budget the Bot gave its worker at spawn time.
RUN_MAX_TURNS = 2
#: Tool requests the follow-up's prompt makes.
REQUESTS = 5


def _request(request_id: int) -> LLMEvent:
    command = f"echo {request_id}"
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


@pytest.mark.asyncio
async def test_a_follow_up_runs_under_its_runs_turn_limit() -> None:
    await asyncio.to_thread(create_agent_folder, RUN_ID, memory_mode="persistent")
    await asyncio.to_thread(write_run_agent, RUN_ID, "")
    sessions = _mock_sessions(resumed=True)
    sessions.get_approval_policy = MagicMock(return_value="auto")
    provider = sessions.get_or_create.return_value[0]
    approved: list[object] = []
    refused: list[object] = []
    provider.approve_tool = AsyncMock(side_effect=lambda rid, *a, **k: approved.append(rid))
    provider.reject_tool = AsyncMock(side_effect=lambda rid, *a, **k: refused.append(rid))
    provider.cancel = AsyncMock(return_value="not_acked")

    async def _prompt(*_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        for request_id in range(1, REQUESTS + 1):
            yield _request(request_id)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn", usage=TurnUsage())

    provider.stream = MagicMock(side_effect=lambda *a, **kw: _prompt())
    manager = _manager(sessions)
    manager._ctx_builder.hooks.on_tool_call = MagicMock(
        return_value=ToolHookResult(action=TOOL_ALLOW)
    )
    # The configured default (0, no limit) must be wider than the run's budget, or the
    # test proves nothing.
    assert manager._default_turn_limit == 0 and REQUESTS > RUN_MAX_TURNS
    run = SubagentInfo(id=RUN_ID, task="fix the parser", max_turns=RUN_MAX_TURNS)
    manager._agents[RUN_ID] = run
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch.object(manager, "_promote_conversation", return_value=object()),
    ):
        ok, detail = await manager.follow_up_run(RUN_ID, "also fix the lexer")
        assert ok, detail
        run.done = True  # the run's turn ends, so the watcher dispatches
        # Wait on the follow-up's own record, which outlives its task: the task entry
        # can come and go between polls when the doubled provider answers at once.
        await async_wait_until(
            lambda: any(
                i.done and k not in manager._tasks
                for k, i in manager._agents.items()
                if k != RUN_ID
            ),
            describe=lambda: f"the follow-up never finished: {sorted(manager._agents)!r}",
        )
    (follow_up,) = [i for k, i in manager._agents.items() if k != RUN_ID]
    assert follow_up.conversation_key == f"subagent:{RUN_ID}"
    # The follow-up is held to the run's budget: two calls, then the limit's refusal.
    assert len(approved) == RUN_MAX_TURNS, (
        f"the follow-up approved {len(approved)} tool calls on a run limited to "
        f"{RUN_MAX_TURNS} (its limit: {manager._effective_turn_limit(follow_up)})"
    )
    assert len(refused) == 1
    assert follow_up.error == f"turn_limit:{RUN_MAX_TURNS}"
