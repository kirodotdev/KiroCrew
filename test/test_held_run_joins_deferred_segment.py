"""A reply survives a compaction when a held run joins a segment whose cut was deferred.

A value split across a tool call leaves its first part held by the stream
redactor at the cut. A second tool call that lands inside an open options
marker defers its own cut and records the open segment. The first output the
redactor releases afterwards puts the held run in front of that segment, and a
real ``completed`` compaction terminal then finalizes the pending text only when
it starts with the record, so the record takes the run in front too.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``). The
controls keep the reply on both the old and the new code: no value split, no
compaction, and a run that settles before the second tool call.
"""

from __future__ import annotations

import pytest
from redaction_structured_cases import github_classic
from turn_harness import Do, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
)

_KEY = github_classic(seed=33)
_HEAD, _TAIL = _KEY[:12], _KEY[12:]
_ANSWER = "The script printed 1, so the build is green."
_AFTER = "Nothing is pending; I already answered."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])
#: Assembled from a fragment: a whole marker literal in a test file is a live UI
#: control marker (see test_segment_cut_constructs.py).
_OPEN_OPTIONS = "[" + "OPTIONS:"
_PROSE = " ".join(["A plain sentence of prose that goes on."] * 12)


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _tool(tcid: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tcid, title="read_file", tool_kind="read")


def _compaction() -> list[AcpEvent]:
    return [
        AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
        AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary"),
    ]


async def _saved(first: str, continued: str, *, compact: bool = True) -> list[str]:
    """The assistant rows of a turn: *first* then a tool call, *continued* then an
    open options marker and a second tool call, the marker's close with the
    answer, then a compaction (when *compact*) and one more sentence."""
    events = [
        _text(first),
        _tool("t1"),
        _text(continued + _OPEN_OPTIONS),
        _tool("t2"),
        _text(" Ship it | Wait a day]\n" + _ANSWER),
        *(_compaction() if compact else []),
        _text(_AFTER),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    return [str(row.get("content")) for row in record.rows("assistant")]


def _answer_rows(saved: list[str]) -> list[str]:
    return [text for text in saved if _ANSWER in text]


@pytest.mark.asyncio
async def test_reply_kept_when_a_held_run_joins_a_deferred_segment():
    saved = await _saved("Key is " + _HEAD, _TAIL)
    assert len(_answer_rows(saved)) == 1, saved
    assert any(_AFTER in text for text in saved), saved
    assert not any(_TAIL in text or _HEAD in text for text in saved), saved


@pytest.mark.asyncio
async def test_rows_match_a_turn_without_the_compaction():
    # Without the compaction the closing sentence joins the answer's row; the
    # row is otherwise the same, and what it redacts is the same.
    with_compaction = await _saved("Key is " + _HEAD, _TAIL)
    without = await _saved("Key is " + _HEAD, _TAIL, compact=False)
    redacted = [text for text in with_compaction if "[REDACTED" in text]
    assert redacted == [text.removesuffix(_AFTER) for text in without if "[REDACTED" in text]
    assert len(redacted) == 1 and _ANSWER in redacted[0], redacted


# Controls: the same turn keeps its reply on the code before and after the fix.


@pytest.mark.asyncio
async def test_control_no_split_value_keeps_the_reply():
    saved = await _saved("Key is plain words", " go on")
    assert len(_answer_rows(saved)) == 1, saved


@pytest.mark.asyncio
async def test_control_no_compaction_keeps_the_reply():
    saved = await _saved("Key is " + _HEAD, _TAIL, compact=False)
    assert len(_answer_rows(saved)) == 1, saved


@pytest.mark.asyncio
async def test_control_run_settled_before_the_second_tool_call_keeps_the_reply():
    saved = await _saved("Key is " + _HEAD, _TAIL + " " + _PROSE)
    assert len(_answer_rows(saved)) == 1, saved
    assert not any(_TAIL in text or _HEAD in text for text in saved), saved


@pytest.mark.asyncio
async def test_control_no_record_appears_when_no_cut_was_deferred():
    # The held run joins a segment no cut was deferred over: there is no record,
    # and joining the run makes none.
    seen: list[str] = []

    def _read(ctx) -> None:
        seen.append(ctx.slot._steer_segment_cut.args[0]._deferred_cut_text)

    events = [
        _text("Key is " + _HEAD),
        _tool("t1"),
        _text(_TAIL + " " + _PROSE),
        Do(_read),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]
    record = await run_turn(TurnScript(events=events), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    assert seen == [""]
