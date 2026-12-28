"""The retry of a Resume still carries the request the crash cut.

A gateway that dies right after a message leaves the engine without it, so the first
prompt on the session it resumes natively carries the cut turn (``[INTERRUPTED TURN``).
When the model refuses that prompt (a throttle, a dropped connection) the engine drops
it, restore included, and the retry used to go out as the bare "[Continue]" text: the
agent answered the message BEFORE the last one. Pinned: every prompt carries the cut
turn until one lands, over the automatic ladder and over a second Resume press after
the ladder gave up; the turn after a landed one does not carry it again.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite
from test_dashboard_chat_transient_throttle import _THROTTLE_FRAME, _KasHistory

from kiro_crew.dashboard.chat_utils import _MANUAL_RESUME_MSG

_CUT = "Reply with exactly MSG-2"


class _Marks:
    """The re-injection flag of one session: marked by a failed turn, cleared as it is read."""

    def __init__(self) -> None:
        self.armed = False

    def mark(self, _key) -> None:
        self.armed = True

    def consume(self, _key) -> bool:
        armed, self.armed = self.armed, False
        return armed


def _resumed_chat(tmp_path, monkeypatch, kas: _KasHistory):
    """A chat whose last request was cut, on a session the first claim resumed natively."""
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    builder.conversation_log = MagicMock()
    monkeypatch.setattr(
        builder, "build_message", lambda text, *a, **k: (text, MagicMock(action=None, text=""))
    )
    state = _make_state(tmp_path, context_builder=builder)
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    client = _TransientSuite._client(kas.stream)
    client.client = MagicMock(resumed=True)
    client.discard_unanswered_prompt = AsyncMock(side_effect=kas.discard_unanswered_prompt)
    _TransientSuite._wire_sessions(state, client)
    claims = iter([(client, True, True)])
    state.sessions.get_or_create = AsyncMock(
        side_effect=lambda *a, **k: next(claims, (client, False, False))
    )
    marks = _Marks()
    state.sessions.mark_needs_reinjection = MagicMock(side_effect=marks.mark)
    state.sessions.consume_needs_reinjection = MagicMock(side_effect=marks.consume)
    slot = state.get_or_create_slot("cut")
    slot._titled = True
    slot.append("user", "Reply with exactly MSG-1")
    slot.append("assistant", "MSG-1")
    slot.append("user", _CUT)
    return state, slot


async def _press_resume(state, slot) -> None:
    from kiro_crew.dashboard.chat import _run_chat

    row = slot.append("inject", _MANUAL_RESUME_MSG, meta={"injectKind": "recovery"})
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()):
        await _run_chat(
            state, slot, _MANUAL_RESUME_MSG, _current_message=row, _synthetic_recovery_turn=True
        )
        await _TransientSuite._drain_bg(state)


@pytest.mark.asyncio
async def test_each_retry_of_a_throttled_resume_carries_the_cut_request(tmp_path, monkeypatch):
    kas = _KasHistory(failures=2, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)

    await _press_resume(state, slot)

    assert kas.calls == 3
    # The two refused prompts are rewound, so the one the model answered is all it saw.
    assert len(kas.history) == 1
    assert kas.history[0].startswith("[INTERRUPTED TURN")
    assert _CUT in kas.history[0]

    # It landed, so a later continuation on the same session owes nothing.
    await _press_resume(state, slot)
    assert not kas.history[1].startswith("[INTERRUPTED TURN")


@pytest.mark.asyncio
async def test_a_second_resume_after_the_ladder_gave_up_carries_it_too(tmp_path, monkeypatch):
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES

    kas = _KasHistory(failures=TRANSIENT_RETRIES + 1, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)

    await _press_resume(state, slot)
    assert kas.calls == TRANSIENT_RETRIES + 1

    await _press_resume(state, slot)
    assert kas.history[-1].startswith("[INTERRUPTED TURN")
    assert _CUT in kas.history[-1]
