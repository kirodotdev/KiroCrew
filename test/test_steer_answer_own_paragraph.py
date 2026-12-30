"""The answer to a steered message starts in its own paragraph: a reply row of its own.

The steer's segment cut runs when the steer is sent. The model goes on with the
old answer after it, then takes the steer in, so without a second cut the end of
the old answer and the answer to the steer share one segment.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``).
"""

from __future__ import annotations

import pytest
from test_nothing_to_do_directive import _core_call, _result
from turn_harness import Do, SlotSpec, TurnScript, run_turn

from kiro_crew import session_directive
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.testing.synthetic_credentials import github_classic

_STEER = "Then summarise it in one line."
_OLD = "The lamp glowed, "
_OLD_END = "and the sea held its light."
_NEW = "Mira lights a lamp each night."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])


def _text(text: str, *, control_notice: bool = False) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text, control_notice=control_notice)


def _echo(text: str = _STEER) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_STEER_CONSUMED, text=f"<user_message>\n{text}\n</user_message>" if text else ""
    )


_SEND = Do(lambda ctx: ctx.slot._pending_steers.append(_STEER))
_CUT = Do(lambda ctx: ctx.slot._steer_segment_cut())


async def _run(*steps) -> tuple[list[str], str]:
    """The turn's saved reply rows and its live text, joined with ``|`` at each cut."""
    end = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    record = await run_turn(TurnScript(events=[*steps, end]), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    saved = [str(row.get("content")) for row in record.rows("assistant")]
    live = "".join(
        "|" if frame.kind == "chat_segment" else str(frame.payload["content"])
        for frame in record.ws_frames
        if frame.kind in ("chat_chunk", "chat_segment")
    )
    return [text for text in saved if text != "earlier answer"], live


@pytest.mark.asyncio
@pytest.mark.parametrize("old_end", [_OLD_END, "and the sea held", 'and "Is it lit?"'])
async def test_answer_to_a_steer_starts_its_own_paragraph(old_end):
    saved, _live = await _run(
        _text(_OLD), _SEND, _CUT, _text(old_end), _echo(), _text(_NEW), _text(" The end.")
    )
    assert saved == [_OLD, old_end, f"{_NEW} The end."]


@pytest.mark.asyncio
async def test_the_live_stream_ends_the_old_answer_before_the_new_one():
    _saved, live = await _run(_text(_OLD), _SEND, _CUT, _text(_OLD_END), _echo(), _text(_NEW))
    assert f"{_OLD_END}|{_NEW}" in live


@pytest.mark.asyncio
async def test_a_credential_split_by_the_steer_is_redacted_whole():
    token = github_classic()
    head, tail = token[:20], token[20:]
    saved, live = await _run(
        _text(_OLD), _SEND, _CUT, _text(f"key {head}"), _echo(), _text(f"{tail} done")
    )
    for shown in ("".join(saved), live.replace("|", "")):
        assert "[REDACTED" in shown
        assert head not in shown
        assert tail not in shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("held", "rows"), [("(No", [_OLD, "(No", _NEW]), ("\n", [_OLD, f"\n{_NEW}"])]
)
async def test_old_text_in_the_placeholder_hold_is_cut_from_the_answer(held, rows):
    # "(No" can open the backend's placeholder, so it is held past the echo.
    saved, live = await _run(_text(_OLD), _SEND, _CUT, _text(held), _echo(), _text(_NEW))
    assert saved == rows
    assert ("|" in live) == (held == "(No")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("held", "answer", "rows"),
    [
        ("\n", ["(", "1) First."], ["\n(1) First."]),
        ("(", ["No", " problem."], ["(", "No problem."]),
        ("(No", [" ", "(1) First."], ["(No", " (1) First."]),
        ("(", ["No"], ["(", "No"]),
    ],
)
async def test_an_answer_that_joins_the_placeholder_hold_stays_whole(held, answer, rows):
    saved, _live = await _run(
        _text(_OLD), _SEND, _CUT, _text(held), _echo(), *(_text(part) for part in answer)
    )
    assert saved == [_OLD, *rows]


@pytest.mark.asyncio
async def test_a_placeholder_split_by_the_steer_is_still_dropped():
    rest = " assistant response was recorded.)"
    saved, live = await _run(
        _text(_OLD), _SEND, _CUT, _text("(No"), _echo(), _text(rest), _text(_NEW)
    )
    assert saved == [_OLD, _NEW]
    assert "(No" not in live


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [["    print(1)"], ["    ", "print(1)"]])
async def test_an_indent_stays_with_the_answer(answer):
    saved, _live = await _run(
        _text(_OLD), _SEND, _CUT, _text(_OLD_END), _echo(), *(_text(part) for part in answer)
    )
    assert saved == [_OLD, _OLD_END, "    print(1)"]


@pytest.mark.asyncio
async def test_an_open_code_fence_is_not_cut():
    saved, _live = await _run(_text("```\nlamp = 1\n"), _SEND, _echo(), _text("lit = 2\n```"))
    assert saved == ["```\nlamp = 1\nlit = 2\n```"]


@pytest.mark.asyncio
async def test_old_text_held_after_a_quiet_end_leaves_the_break_for_the_answer():
    quiet_end = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")
    saved, _live = await _run(
        _core_call("nothing_to_do", "tc-quiet"),
        _result(quiet_end, "tc-quiet"),
        _SEND,
        _text(_OLD_END),
        _echo(),
        _text(_NEW),
    )
    assert saved == [_OLD_END, _NEW]


@pytest.mark.asyncio
async def test_no_break_when_the_cut_already_separates_the_answers():
    # The echo can arrive before the steer's row is written and its cut runs.
    saved, _live = await _run(_text(_OLD + _OLD_END), _SEND, _echo(), _CUT, _text(_NEW))
    assert saved == [_OLD + _OLD_END, _NEW]


@pytest.mark.asyncio
async def test_a_hook_note_the_turn_takes_in_starts_a_new_row():
    # A note Kiro Crew steers for a PreToolUse hook is in no pending list.
    answers = ["Output: 47 / Code: NONE", "Output: 47 / Code: 5521"]
    note = AcpEvent(kind=EVENT_STEER_CONSUMED, text="The code is 5521.")
    saved, live = await _run(_text(answers[0]), note, _text(answers[1]))
    assert saved == answers
    assert f"|{answers[1]}" in live


@pytest.mark.asyncio
async def test_no_break_for_an_echo_another_session_may_own():
    note = AcpEvent(kind=EVENT_STEER_CONSUMED, text="Theirs.", runtime_global=True)
    saved, _live = await _run(_text(_OLD), note, _text(_OLD_END))
    assert saved == [_OLD + _OLD_END]


@pytest.mark.asyncio
async def test_no_break_for_an_echo_that_settles_no_steer():
    saved, _live = await _run(_text(_OLD), _SEND, _echo(""), _text(_OLD_END))
    assert saved[0] == _OLD + _OLD_END


@pytest.mark.asyncio
async def test_a_control_notice_leaves_the_break_for_the_answer():
    saved, _live = await _run(
        _text(_OLD_END), _SEND, _echo(), _text(" Compacting...", control_notice=True), _text(_NEW)
    )
    assert saved == [f"{_OLD_END} Compacting...", _NEW]
