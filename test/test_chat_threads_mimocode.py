"""A reply-thread turn on MiMo Code runs read-only on the Side Chat's session shape.

The thread reuses ``test_chat_threads``' helpers and its two autouse fixtures (the
in-flight reset and the threads flag), imported so they apply here as well.
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state
from test_chat_threads import (  # noqa: F401 (autouse)
    _arm_turn,
    _identity,
    _member_slot,
    _no_carry_over,
    _parent,
    _seed_reply,
    _threads_on,
)

from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.chat_threads import _run_thread_turn


@pytest.mark.asyncio
async def test_a_mimocode_turn_runs_read_only_on_a_side_session(tmp_path, monkeypatch):
    """On MiMo Code the thread gets the Side Chat's MiMo Code shape: the base agent's
    session requested with ``side_read_only`` (no derived kiro spec, which MiMo Code
    would not read), READ_ONLY, and a boundary with reads and searches but no shell
    or web tool."""
    state = _make_state(tmp_path)
    slot, mid = _member_slot(state)
    calls = _arm_turn(state, monkeypatch, answer="ok", backend="mimocode")
    assert _seed_reply(state, slot, mid, "user", "hi") == "ok"
    await _run_thread_turn(
        state, slot, mid, "run-1", "hi", _parent(), [], f"{slot.key}:{mid}", _identity(state, slot)
    )
    acquired = next(c for c in calls if "key" in c)
    streamed = next(c for c in calls if "message" in c)
    assert acquired["agent"] == "kirocrew"
    assert acquired["side_read_only"] is True
    assert streamed["approval_policy"] == chat_threads.ToolApprovalPolicy.READ_ONLY
    assert chat_threads.THREAD_BOUNDARY_PROMPT_NO_WEB in streamed["message"]
    assert chat_threads.THREAD_BOUNDARY_PROMPT_NO_SHELL not in streamed["message"]
