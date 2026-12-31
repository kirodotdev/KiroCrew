"""The retry of a Resume still carries the request the crash cut.

A gateway that dies right after a message leaves the engine without it, so the first
prompt on the session it resumes natively carries the cut turn (``[INTERRUPTED TURN``).
When the model refuses that prompt (a throttle, a dropped connection) the engine drops
it, restore included, and a bare "[Continue]" retry makes the agent answer the message
BEFORE the last one. Pinned: every prompt carries the cut turn until one lands, over the
automatic ladder and over a second Resume press after the ladder gave up; the turn after
a landed one does not carry it again, and a finished turn is never restored. No attempt
quotes a system notice the gateway wrote into the cut turn.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite
from test_dashboard_chat_transient_throttle import _THROTTLE_FRAME, _KasHistory

from kiro_crew.dashboard import chat_utils
from kiro_crew.dashboard.chat_utils import _MANUAL_CONTINUE_MSG, _MANUAL_RESUME_MSG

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
@pytest.mark.parametrize("text_name", ["_MANUAL_RESUME_MSG", "_AUTO_RESUME_MSG"])
async def test_each_retry_of_a_throttled_resume_carries_the_cut_request(
    tmp_path, monkeypatch, text_name
):
    text = getattr(chat_utils, text_name)
    kas = _KasHistory(failures=2, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)

    await _press_resume(state, slot, text)

    assert kas.calls == 3
    # The two refused prompts are rewound, so the one the model answered is all it saw.
    assert len(kas.history) == 1
    assert kas.history[0].startswith("[INTERRUPTED TURN")
    assert _CUT in kas.history[0]

    # It landed, so a later continuation on the same session owes nothing.
    await _press_resume(state, slot, text)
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
async def test_a_resumed_turn_ends_the_note_that_a_person_stopped_it(tmp_path, monkeypatch):
    from kiro_crew import worker_ended

    state, slot = _resumed_chat(tmp_path, monkeypatch, _KasHistory(failures=0, frame=""))
    worker_ended.note(slot.key, worker_ended.STOPPED)
    await _press_resume(state, slot)
    assert worker_ended.current(slot.key) is None


@pytest.mark.asyncio
async def test_a_retry_with_a_notice_in_front_carries_it_too(tmp_path, monkeypatch):
    kas = _KasHistory(failures=1, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    slot._pending_subagent_failures.append("[Subagent] the lint run timed out")

    await _press_resume(state, slot)

    assert "the lint run timed out" in kas.history[0]
    assert kas.history[0].startswith("[INTERRUPTED TURN") and _CUT in kas.history[0]


class _EveryPrompt(_KasHistory):
    """Also keeps the prompts the model refused, which the session's history drops."""

    def __init__(self, failures: int, frame: dict) -> None:
        super().__init__(failures, frame)
        self.sent: list[str] = []

    async def stream(self, msg):
        self.sent.append(msg)
        async for event in super().stream(msg):
            yield event


@pytest.mark.asyncio
async def test_no_attempt_of_a_refused_resume_quotes_a_gateway_notice(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_turn.recovery import (
        COMPACT_AFTER_TURN_NOTICE,
        COMPACT_AFTER_TURN_NOTICE_KIND,
    )

    kas = _EveryPrompt(failures=2, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    slot.append("assistant", "Working on MSG-2")
    notice = COMPACT_AFTER_TURN_NOTICE.format(pct=81.0, limit=80.0)
    slot.append(
        "assistant",
        notice,
        "msg msg-a",
        meta={"kind": "compaction", "notice": COMPACT_AFTER_TURN_NOTICE_KIND},
    )

    await _press_resume(state, slot)

    # Two refused attempts and the one that landed: each carried the block, none the notice.
    assert len(kas.sent) == 3
    for prompt in kas.sent:
        assert prompt.startswith("[INTERRUPTED TURN")
        assert "Working on MSG-2" in prompt
        assert notice not in prompt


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "still_owed"),
    [
        ("/tmp/build.log shows an error, explain it", False),
        ("/plain what is a queue", False),
        ("/compact", True),
    ],
    ids=["a-path", "a-prompt-of-their-own", "a-command"],
)
async def test_a_failed_request_that_begins_with_a_slash_is_a_request(
    tmp_path, monkeypatch, text, still_owed
):
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES

    kas = _KasHistory(failures=2 * (TRANSIENT_RETRIES + 1), frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    await _press_resume(state, slot)
    row = slot.append("user", text)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()):
        await _run_chat(state, slot, text, _current_message=row)
        await _TransientSuite._drain_bg(state)

    assert (_CUT in slot._owed_cut_turn[1]) is still_owed


@pytest.mark.asyncio
async def test_the_retry_of_an_automatic_recovery_carries_it_too(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_runner import _RECOVERY_TURN_META_KEY
    from kiro_crew.dashboard.chat_utils import _CONN_RECOVER_MSG

    kas = _KasHistory(failures=1, frame=_THROTTLE_FRAME)
    state, slot = _resumed_chat(tmp_path, monkeypatch, kas)
    meta = {"injectKind": "recovery", _RECOVERY_TURN_META_KEY: "t"}
    row = slot.append("inject", _CONN_RECOVER_MSG, meta=meta)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()):
        await _run_chat(
            state, slot, row["content"], _current_message=row, _synthetic_recovery_turn=True
        )
        await _TransientSuite._drain_bg(state)

    assert kas.calls == 2
    assert kas.history[0].startswith("[INTERRUPTED TURN") and _CUT in kas.history[0]


def _rows(*rows):
    return [
        {"role": role, "content": content, "ts": str(i), "meta": meta}
        for i, (role, content, meta) in enumerate(rows)
    ]


_RESUME = ("inject", _MANUAL_RESUME_MSG, {"injectKind": "recovery"})
_ERROR = ("error", "throttled", {})
_LATER = ("user", "Reply with exactly MSG-3", {})


def _slot_that_owes_the_cut_turn(rows):
    from kiro_crew.dashboard.cut_turn import cut_turn_preamble

    slot = MagicMock(_owed_cut_turn=("", ""))
    assert _CUT in cut_turn_preamble(slot, rows, resume_row=rows[1], resumed=True)
    return slot


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("later_landed", [False, True])
def test_a_waiting_retry_goes_on_with_its_own_turn(later_landed, resumed):
    """Whatever a request that ran in front of it did, and what rows that one left."""
    from kiro_crew.dashboard import cut_turn

    rows = _rows(("user", _CUT, {}), _RESUME, _ERROR, _LATER, ("assistant", "MSG-3", {}))
    slot = _slot_that_owes_the_cut_turn(rows)
    mark = cut_turn.retry_meta(slot, rows[1], continuation=True)
    cut_turn.settle_cut_turn(slot, rows[1], continuation=True, landed=False)
    cut_turn.settle_cut_turn(slot, rows[3], continuation=False, landed=later_landed)

    for _attempt in range(2):
        rows += _rows((*_RESUME[:2], {"recoveryTurnId": "t", **mark}), _ERROR)
        block = cut_turn.cut_turn_preamble(slot, rows, resume_row=rows[-2], resumed=resumed)
        assert _CUT in block and "MSG-3" not in block
        assert cut_turn.retry_meta(slot, rows[-2], continuation=True) == mark
        cut_turn.settle_cut_turn(slot, rows[-2], continuation=True, landed=False)

    # A new Resume after the retries are spent goes on with the same turn.
    rows += _rows(_RESUME)
    assert block == cut_turn.cut_turn_preamble(slot, rows, resume_row=rows[-1], resumed=False)


@pytest.mark.parametrize("resumed", [False, True])
def test_a_later_request_that_failed_is_not_answered_with_the_older_one(resumed):
    from kiro_crew.dashboard import cut_turn

    rows = _rows(("user", _CUT, {}), _RESUME, _ERROR, _LATER, _ERROR)
    slot = _slot_that_owes_the_cut_turn(rows)
    cut_turn.settle_cut_turn(slot, rows[1], continuation=True, landed=False)
    assert cut_turn.retry_meta(slot, rows[3], continuation=False) == {}
    cut_turn.settle_cut_turn(slot, rows[3], continuation=False, landed=False)

    for meta in ({"recoveryTurnId": "t"}, {}):
        rows += _rows((*_RESUME[:2], meta))
        block = cut_turn.cut_turn_preamble(slot, rows, resume_row=rows[-1], resumed=resumed)
        assert _CUT not in block and ("MSG-3" in block) is resumed
        slot._owed_cut_turn = ("", "")


def test_a_trimmed_window_keeps_the_text_and_a_landed_prompt_drops_it():
    from kiro_crew.dashboard import cut_turn

    rows = _rows(("user", _CUT, {}), _RESUME)
    slot = _slot_that_owes_the_cut_turn(rows)
    again = _rows(_RESUME)

    assert _CUT in cut_turn.cut_turn_preamble(slot, again, resume_row=again[0], resumed=True)
    cut_turn.settle_cut_turn(slot, again[0], continuation=True, landed=True)
    assert not cut_turn.cut_turn_preamble(slot, again, resume_row=again[0], resumed=False)
