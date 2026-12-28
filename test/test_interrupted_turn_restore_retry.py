"""The retry of a Resume still carries the request the crash cut.

A gateway that dies right after a message leaves the engine without it, so the first
prompt on the session it resumes natively carries the cut turn (``[INTERRUPTED TURN``).
When the model refuses that prompt (a throttle, a dropped connection) the engine drops
it, restore included, and a bare "[Continue]" retry makes the agent answer the message
BEFORE the last one. Pinned: every prompt carries the cut turn until one lands, over the
automatic ladder and over a second Resume press after the ladder gave up; the turn after
a landed one does not carry it again, and a finished turn is never restored.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite
from test_dashboard_chat_transient_throttle import _THROTTLE_FRAME, _KasHistory

from kiro_crew.dashboard.chat_utils import _MANUAL_CONTINUE_MSG, _MANUAL_RESUME_MSG
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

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


async def _press_resume(state, slot, text: str = _MANUAL_RESUME_MSG) -> None:
    from kiro_crew.dashboard.chat import _run_chat

    row = slot.append("inject", text, meta={"injectKind": "recovery"})
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()):
        await _run_chat(state, slot, text, _current_message=row, _synthetic_recovery_turn=True)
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


@pytest.mark.asyncio
async def test_a_retry_with_a_notice_in_front_carries_it_too(tmp_path, monkeypatch):
    kas = _KasHistory(failures=1, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    slot._pending_subagent_failures.append("[Subagent] the lint run timed out")

    await _press_resume(state, slot)

    assert "the lint run timed out" in kas.history[0]
    assert kas.history[0].startswith("[INTERRUPTED TURN") and _CUT in kas.history[0]


@pytest.mark.asyncio
async def test_a_message_answered_between_two_retries_is_not_taken_for_the_cut_one(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat import _run_chat

    kas = _KasHistory(failures=1, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    row = slot.append("inject", _MANUAL_RESUME_MSG, meta={"injectKind": "recovery"})

    async def _wait(*_a, **_k):
        # A message sent while the retry waits runs before it; then the retry is refused too.
        if not any(item.get("content") == "Reply with exactly MSG-3" for item in slot._queue):
            slot.queue_insert(0, "Reply with exactly MSG-3", directive_user_origin=True)

    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock(side_effect=_wait)):
        await _run_chat(
            state, slot, row["content"], _current_message=row, _synthetic_recovery_turn=True
        )
        await _TransientSuite._drain_bg(state)

    last = [prompt for prompt in kas.history if "[INTERRUPTED TURN" in prompt][-1]
    assert _CUT in last and "MSG-3" not in last.split("[END INTERRUPTED TURN]")[0]
    retries = [m for m in slot.messages if (m.get("meta") or {}).get("cutTurn")]
    assert len(retries) == 1


@pytest.mark.asyncio
async def test_a_finished_turn_is_not_restored_after_a_failed_continue(tmp_path, monkeypatch):
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES

    kas = _KasHistory(failures=TRANSIENT_RETRIES + 1, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    slot.append("assistant", "MSG-2")

    await _press_resume(state, slot, _MANUAL_CONTINUE_MSG)
    await _press_resume(state, slot)

    assert not any("[INTERRUPTED TURN" in prompt for prompt in kas.history)


@pytest.mark.parametrize("answered", [False, True])
def test_a_resume_goes_on_with_the_newest_request_that_got_no_answer(answered):
    """A later request that failed is the one to finish; one that was answered is not."""
    from kiro_crew.dashboard.cut_turn import RETRY_META_KEY, cut_turn_preamble

    slot = MagicMock(_owed_cut_turn=("", ""))
    rows = [{"role": "user", "content": _CUT, "ts": "1"}]
    assert _CUT in cut_turn_preamble(slot, rows, resume_row=None, resumed=True)

    rows += [
        {"role": "inject", "content": _MANUAL_RESUME_MSG, "meta": {"injectKind": "recovery"}},
        {"role": "error", "content": "throttled"},
        {"role": "user", "content": "Reply with exactly MSG-3", "ts": "2"},
        {"role": "assistant" if answered else "error", "content": "MSG-3 or throttled"},
    ]
    for resumed in (False, True):
        block = cut_turn_preamble(slot, rows, resume_row=None, resumed=resumed)
        assert (_CUT in block, "MSG-3" in block) == (answered, not answered)

    # The first request's own retry waited behind the later one: it goes on with the first.
    retry = {
        "role": "inject",
        "content": _MANUAL_RESUME_MSG,
        "meta": {"injectKind": "recovery", RETRY_META_KEY: "1"},
    }
    rows += [retry, {"role": "error", "content": "throttled"}, dict(retry)]
    again = cut_turn_preamble(slot, rows, resume_row=rows[-1], resumed=False)
    assert _CUT in again and "MSG-3" not in again
    # And so does a new Resume after that retry failed, unless the later one failed too.
    block = cut_turn_preamble(slot, rows, resume_row=None, resumed=False)
    assert (_CUT in block, "MSG-3" in block) == (answered, not answered)

    # The window dropped every request: the text stays.
    assert block == cut_turn_preamble(slot, rows[-1:], resume_row=None, resumed=True)


@pytest.mark.parametrize(
    ("carried", "landed", "retry_waits", "kept"),
    [
        (True, True, True, False),
        (True, False, False, True),
        # A message sent into the refused turn runs before that turn's retry.
        (False, True, True, True),
        (False, True, False, False),
    ],
)
def test_what_drops_the_owed_turn(carried, landed, retry_waits, kept):
    from kiro_crew.dashboard.cut_turn import settle_cut_turn

    slot = MagicMock(_owed_cut_turn=("the row", "the cut turn"))
    slot._queue = [{"kind": SYNTHETIC_RECOVERY_KIND}] if retry_waits else [{"content": "hi"}]

    settle_cut_turn(slot, carried=carried, landed=landed)

    assert bool(slot._owed_cut_turn[1]) is kept
