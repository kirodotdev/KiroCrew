"""A notice posted while a reply streams leaves none of the reply's chunk rows behind.

A Kiro Workflows step note, a background task's end or a guard's notice can land in
a chat whose turn is mid-reply. ``_flush_segment`` walks back to that row only, so it
also has to drop the chunk rows above it: a page that reads the chat draws each one left
as a second copy of the start of the reply. Driven through the real ``_run_chat``
(``turn_harness.run_turn``).
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state
from turn_harness import Do, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard.chat import _flush_segment
from kiro_crew.dashboard.state import append_and_surface

_BEFORE = "The build is green, and "
_AFTER = "the release notes are ready."
_NOTE = "Workflow quick-run completed in 7s."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _post_notice(ctx) -> None:
    append_and_surface(ctx.state, ctx.slot, "notice", _NOTE, "msg msg-info")


@pytest.mark.asyncio
async def test_a_notice_between_two_chunks_leaves_one_copy_of_the_reply():
    record = await run_turn(
        TurnScript(
            events=[
                _text(_BEFORE),
                Do(_post_notice),
                _text(_AFTER),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        ),
        slot=_SLOT,
    )

    assert record.stop_reason == STOP_REASON_END_TURN
    assert [row["content"] for row in record.window if row["role"] == "chunk"] == []
    shown = [row["content"] for row in record.window if row["role"] in ("assistant", "notice")]
    assert shown.count(_BEFORE + _AFTER) == 1
    assert shown.count(_NOTE) == 1


def test_rows_above_the_notice_keep_their_place(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    slot = (state := _make_state(tmp_path)).get_or_create_slot("s1")
    stop = '{"kind": "stop_event"}'
    slot.append("user", "earlier")
    slot.append("system", stop, stop)
    slot.append("user", "now")
    slot.append("chunk", "one ", "chunk")
    slot.append("tool", "ran", "tool")
    slot.append("notice", _NOTE, "msg msg-info")
    slot.append("chunk", "two", "chunk")

    _flush_segment(state, slot, "one two")

    assert [(m["role"], m["content"]) for m in slot.messages] == [
        ("user", "earlier"),
        ("system", stop),
        ("user", "now"),
        ("tool", "ran"),
        ("notice", _NOTE),
        ("assistant", "one two"),
    ]
    assert [m for m in slot._pending if m.get("role") == "chunk"] == []
