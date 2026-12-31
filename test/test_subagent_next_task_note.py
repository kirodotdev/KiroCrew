"""A continued sub-agent's task opens with ``_NEXT_TASK_NOTE``; no other run's does.

The restored history holds the task before this one, and a limit that task put on its own reply
("do not name the file") reads as still in force there. The note says whose limits those were. It
is part of the run's message only: the recorded task and the text skills match stay the caller's.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
import subagent_continuable_helpers
from subagent_continuable_helpers import _manager, _mock_sessions

from kiro_crew.subagent import SubagentManager
from kiro_crew.subagent_parts.run_limits import _NEXT_TASK_NOTE, _SYSTEM_PREFIX
from kiro_crew.subagent_persistence import create_agent_folder, write_run_agent
from kiro_crew.testing.wait import await_until

# ``SubagentManager.spawn`` refuses while the host looks short of memory, which is the runner's
# state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers

_TASK = "name the file the fix is in"


def _build_call(manager: SubagentManager) -> tuple[str, str]:
    """The message the run built and the text its skills match."""
    build = manager._ctx_builder.build_message
    assert isinstance(build, MagicMock) and build.called, "build_message was never reached"
    return build.call_args.args[0], build.call_args.kwargs["skill_trigger_text"]


async def _continued(run_id: str, agent: str = "") -> tuple[str, str]:
    await asyncio.to_thread(create_agent_folder, run_id, memory_mode="persistent")
    await asyncio.to_thread(write_run_agent, run_id, agent)
    manager = _manager(_mock_sessions(resumed=True))
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent._validate_agent", side_effect=lambda name, cwd: (name, "", "")),
        patch.object(manager, "_promote_conversation", return_value=object()),
    ):
        info = manager.continue_conversation(run_id, _TASK, agent=agent)
        assert info is not None and not info.error, info
        await await_until(manager._tasks[info.id], what="the continued run finishing")
    assert info.task == _TASK
    return _build_call(manager)


@pytest.mark.asyncio
async def test_an_unnamed_continuation_opens_with_the_note() -> None:
    message, triggers = await _continued("next-unnamed")
    assert message == _NEXT_TASK_NOTE + _SYSTEM_PREFIX + _TASK
    assert triggers == _TASK


@pytest.mark.asyncio
async def test_a_named_agents_continuation_opens_with_the_note() -> None:
    message, triggers = await _continued("next-named", agent="reviewer")
    assert message == _NEXT_TASK_NOTE + _TASK
    assert triggers == _TASK


@pytest.mark.asyncio
async def test_a_first_run_has_no_note() -> None:
    manager = _manager()
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn(_TASK)
        assert info is not None and not info.error, info
        await await_until(manager._tasks[info.id], what="the first run finishing")
    message, _ = _build_call(manager)
    assert message == _SYSTEM_PREFIX + _TASK


def test_the_note_is_true_for_a_run_that_was_cut_off() -> None:
    """A restart resume and a run stopped at a limit are continuations whose task is unfinished."""
    assert "If the one before it is finished" in _NEXT_TASK_NOTE
    assert _NEXT_TASK_NOTE.endswith("\n") and _NEXT_TASK_NOTE.count("\n") == 1
