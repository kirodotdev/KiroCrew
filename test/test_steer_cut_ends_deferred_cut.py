"""A mid-turn steer cut ends a deferred segment cut, so a compaction keeps the reply.

A tool call that lands inside an open code fence defers its segment cut and
records the open segment in ``turn._deferred_cut_text``. A mid-turn steer cut
(``turn_reply_seams._steer_segment_cut``) saves that same pending segment and
clears the accumulator. A real ``completed`` compaction terminal finalizes the
pending text only when it starts with the recorded segment
(``session_events._on_compaction_status``), so a record that outlives the saved
segment makes the terminal reset the answer streamed after the steer instead of
saving it. The compact-after-turn notice reads the same record
(``tool_results._on_tool_result``) and stays quiet while it is set. A clear, an
agent switch and a refused model's fallback hop empty the reply text the same
way (``session_events``), so each ends the deferral too.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``).
"""

from __future__ import annotations

import pytest
from turn_harness import Do, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import (
    EVENT_AGENT_SWITCHED,
    EVENT_CLEAR_STATUS,
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard.chat_runner import COMPACT_AFTER_TURN_NOTICE_KIND

_ANSWER = "The script printed 1, so the build is green."
_AFTER = "Nothing is pending; I already answered."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _tool(tcid: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tcid, title="read_file", tool_kind="read")


def _result(tcid: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id=tcid, tool_output="ok", tool_final=True)


_COMPACT_THEN_END = (
    _text(_ANSWER),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary"),
    _text(_AFTER),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
)

# t1 lands inside the open fence, so its segment cut is deferred.
_DEFERRED = (
    _text("Here is the script:\n```python\nprint(1)\n"),
    _tool("t1"),
    _text("```\nRunning it now."),
)
_PLAIN = (_text("Reading the script."), _tool("t1"), _text("Running it now."))


def _record_of(ctx) -> str:
    # The slot publishes the steer cut bound to the running turn.
    return ctx.slot._steer_segment_cut.args[0]._deferred_cut_text


def _steer(seen: list[str]):
    def _cut(ctx) -> None:
        seen.append(_record_of(ctx))
        ctx.slot._steer_segment_cut()
        seen.append(_record_of(ctx))

    return Do(_cut)


async def _run(head, cut, tail=_COMPACT_THEN_END):
    record = await run_turn(TurnScript(events=[*head, cut, *tail]), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    saved = [str(row.get("content")) for row in record.rows("assistant")]
    stranded = [row for row in record.window if row.get("role") == "chunk"]
    return saved, stranded


@pytest.mark.asyncio
async def test_reply_kept_after_a_steer_cut_ends_a_deferred_cut():
    seen: list[str] = []
    saved, stranded = await _run(_DEFERRED, _steer(seen))
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert any(_AFTER in text for text in saved), saved
    assert stranded == []


@pytest.mark.asyncio
async def test_deferred_record_is_empty_right_after_the_steer_cut():
    seen: list[str] = []
    await _run(_DEFERRED, _steer(seen))
    before, after = seen
    assert before.startswith("Here is the script:"), before
    assert after == ""


@pytest.mark.asyncio
async def test_compact_after_turn_notice_is_not_held_back_after_a_steer_cut():
    def _due(ctx) -> None:
        ctx.state.sessions.compaction_due_after_turn.side_effect = lambda *_a, **_k: True

    seen: list[str] = []
    script = TurnScript(
        events=[*_DEFERRED, _steer(seen), _result("t1"), _text(_AFTER)]
        + [AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)],
        setup=_due,
    )
    record = await run_turn(script, slot=_SLOT)
    kinds = [(row.get("meta") or {}).get("notice") for row in record.window]
    assert kinds.count(COMPACT_AFTER_TURN_NOTICE_KIND) == 1, kinds


# The two controls below pass on main as well: they pin the behaviour the steer
# cut must keep.


@pytest.mark.asyncio
async def test_control_reply_kept_after_a_steer_cut_with_no_earlier_deferral():
    seen: list[str] = []
    saved, stranded = await _run(_PLAIN, _steer(seen))
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert any(_AFTER in text for text in saved), saved
    assert stranded == []


@pytest.mark.asyncio
async def test_control_reply_kept_after_a_tool_cut_ends_the_same_deferral():
    saved, stranded = await _run(_DEFERRED, _tool("t2"))
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert any(_AFTER in text for text in saved), saved
    assert stranded == []


# Three mid-turn resets empty the reply text without a cut: a clear, an agent
# switch, and a refused model's hop to a fallback model. Each ends the deferral
# the same way the steer cut does.
_RESETS = {
    "clear": AcpEvent(kind=EVENT_CLEAR_STATUS),
    "agent_switch": AcpEvent(kind=EVENT_AGENT_SWITCHED, text="kirocrew"),
    "refused_hop": AcpEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=ModelFallbackNotice(
            "model-a", "model-b", "refused", promoted=False, engine="v2"
        ),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", sorted(_RESETS))
async def test_reply_kept_after_a_reset_ends_a_deferred_cut(reset):
    seen: list[str] = []

    def _read(ctx) -> None:
        seen.append(_record_of(ctx))

    record = await run_turn(
        TurnScript(events=[*_DEFERRED, _RESETS[reset], Do(_read), *_COMPACT_THEN_END]),
        slot=_SLOT,
    )
    assert record.stop_reason == STOP_REASON_END_TURN
    saved = [str(row.get("content")) for row in record.rows("assistant")]
    assert seen == [""], seen
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert any(_AFTER in text for text in saved), saved


_SECOND = "The second run printed 2."
_COMPACTION = (
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary"),
)
_TWO_COMPACTIONS_THEN_END = (
    _text(_ANSWER),
    *_COMPACTION,
    _text(_SECOND),
    *_COMPACTION,
    _text(_AFTER),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
)


@pytest.mark.asyncio
async def test_both_replies_kept_across_two_compactions_after_a_steer_cut():
    seen: list[str] = []
    saved, stranded = await _run(_DEFERRED, _steer(seen), _TWO_COMPACTIONS_THEN_END)
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert sum(_SECOND in text for text in saved) == 1, saved
    assert stranded == []


@pytest.mark.asyncio
async def test_text_after_a_terminal_that_met_a_record_it_did_not_match_is_kept():
    """A real compaction terminal resets pending text that does not start with
    the record. The record ends there too, so the next terminal saves what
    streamed after it."""

    def _unmatched(ctx) -> None:
        ctx.slot._steer_segment_cut.args[0]._deferred_cut_text = "a segment that is gone"

    saved, _stranded = await _run(_PLAIN, Do(_unmatched), _TWO_COMPACTIONS_THEN_END)
    assert sum(_SECOND in text for text in saved) == 1, saved
