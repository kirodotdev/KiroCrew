"""A deferred project-change reset spares a Kiro Agent session already in the chat's project.

A project pick on a chat with a session arms ``_pending_reset_history_key``. When the
chat's first turn then creates its session in the picked project, the reset has
nothing left to move, and tearing that session down at the turn's end would stop
what the turn started in it (a Kiro Workflows run included). The consume spends such
a reset with no teardown, but only on Kiro Agent and only while project changes alone
armed it: a session on another harness, a model or session environment change owed
on top, and a project clear all still tear the session down.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import _slot, _state

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.session_control_parts.model_switch import arm_model_switch_reset
from kiro_crew.dashboard.transcript_binding import arm_project_reset

KEY = "dashboard:chat-cov-1"
PICKED = "/work/picked"


def _chat_with_session_in(tmp_path, cwd: str, backend: str = ACP_BACKEND_KAS):
    """A chat whose project is PICKED, and whose live session on *backend* runs in *cwd*."""
    state, slot = _state(tmp_path), _slot()
    slot.project = PICKED
    # Shaped as a started provider: its client is the session on a shared runtime.
    runtime = SimpleNamespace(acp_backend=backend)
    session = SimpleNamespace(runtime=runtime, session_id="acp-1")
    provider = SimpleNamespace(cwd=cwd, client=session)
    state.sessions.get_provider = MagicMock(return_value=provider)
    state.sessions.reset = AsyncMock(return_value=True)
    return state, slot


async def _drain_retry(state, slot_key: str) -> None:
    """Cancel the retry a decline arms, so no task outlives the test's loop."""
    entry = state._pending_reset_retries.pop(slot_key, None)
    if entry is not None:
        entry[1].cancel()
        await asyncio.gather(entry[1], return_exceptions=True)


@pytest.mark.asyncio
async def test_a_session_already_in_the_picked_project_is_kept(tmp_path):
    state, slot = _chat_with_session_in(tmp_path, PICKED)
    arm_project_reset(state, slot, KEY)

    torn_down = await chat_runner._consume_pending_reset(state, slot, allow_discard=True)

    state.sessions.reset.assert_not_awaited()
    assert torn_down is False
    assert slot._pending_reset_history_key is None
    assert slot._pending_reset_project_only is False
    assert slot.key not in state._pending_reset_retries


@pytest.mark.asyncio
async def test_a_session_in_the_picked_project_on_another_harness_is_torn_down(tmp_path):
    # Given: a chat whose live kiro-cli session already runs in the picked project
    state, slot = _chat_with_session_in(tmp_path, PICKED, backend=ACP_BACKEND_KIRO)
    arm_project_reset(state, slot, KEY)

    # When: the project-change reset is consumed
    torn_down = await chat_runner._consume_pending_reset(state, slot, allow_discard=True)

    # Then: the session is torn down, as it was before sessions in the project were spared
    state.sessions.reset.assert_awaited_once_with(KEY, skip_if_busy=True, forget_unused_start=True)
    assert torn_down is True
    assert slot._pending_reset_history_key is None


@pytest.mark.asyncio
async def test_a_session_in_the_old_project_is_still_torn_down(tmp_path):
    state, slot = _chat_with_session_in(tmp_path, "/work/old")
    arm_project_reset(state, slot, KEY)

    torn_down = await chat_runner._consume_pending_reset(state, slot, allow_discard=True)

    state.sessions.reset.assert_awaited_once_with(KEY, skip_if_busy=True, forget_unused_start=True)
    assert torn_down is True
    assert slot._pending_reset_history_key is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first",
    [pytest.param("project", id="model_after_project"), pytest.param("model", id="model_first")],
)
async def test_a_model_change_owed_on_top_still_tears_the_session_down(tmp_path, first):
    state, slot = _chat_with_session_in(tmp_path, PICKED)
    if first == "project":
        arm_project_reset(state, slot, KEY)
        arm_model_switch_reset(state, slot)
    else:
        arm_model_switch_reset(state, slot)
        arm_project_reset(state, slot, KEY)

    torn_down = await chat_runner._consume_pending_reset(state, slot, allow_discard=True)

    state.sessions.reset.assert_awaited_once_with(KEY, skip_if_busy=True, forget_unused_start=True)
    assert torn_down is True


@pytest.mark.asyncio
async def test_a_project_clear_still_tears_the_session_down(tmp_path):
    state, slot = _chat_with_session_in(tmp_path, "/work/old")
    slot.project = ""
    arm_project_reset(state, slot, KEY, clears_cwd=True)

    torn_down = await chat_runner._consume_pending_reset(state, slot, allow_discard=True)

    state.sessions.reset.assert_awaited_once_with(KEY, skip_if_busy=True, forget_unused_start=True)
    assert torn_down is True


@pytest.mark.asyncio
async def test_with_no_live_session_the_reset_stays_owed(tmp_path):
    state, slot = _chat_with_session_in(tmp_path, PICKED)
    state.sessions.get_provider = MagicMock(return_value=None)
    state.sessions.reset = AsyncMock(return_value=False)
    arm_project_reset(state, slot, KEY)

    torn_down = await chat_runner._consume_pending_reset(state, slot)

    assert torn_down is False
    assert slot._pending_reset_history_key == KEY
    assert slot._pending_reset_project_only is True
    await _drain_retry(state, slot.key)


@pytest.mark.asyncio
async def test_a_discard_queued_beside_the_spared_reset_still_lands(tmp_path):
    state, slot = _chat_with_session_in(tmp_path, PICKED)
    arm_project_reset(state, slot, KEY)
    slot._pending_discard_conversation_key = KEY

    await chat_runner._consume_pending_reset(state, slot, allow_discard=True)

    state.sessions.reset.assert_not_awaited()
    state.sessions.discard_conversation.assert_awaited_once()
    assert slot._pending_discard_conversation_key is None
