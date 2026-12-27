"""A row written while the turn is being finished leaves the saved reply alone.

The end-of-turn flush saves the reply, then the turn is saved and its Stop hooks
run with the slot's segment cuts (``turn_reply_seams._steer_segment_cut`` and
``_notice_segment_cut``) still published. A message sent, a steer, or a session
notice in that time cuts the segment first. The reply is already a row, so a cut
that saved it again left the same answer twice in the chat, and emptied the text
the rest of the turn still reads.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``).
"""

from __future__ import annotations

import pytest
from turn_harness import Do, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.dashboard import responsive_chat as rc
from kiro_crew.dashboard.state_parts.session_events import _cut_streamed_segment
from kiro_crew.hooks import HOOK_EVENT_STOP

_REPLY = "The build is green."
_NEXT = "Now deploy it."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])
_TEXT = AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REPLY)
_END = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


def _queued_send(slot) -> None:
    # A waiting send as ``responsive_chat.accept`` queues it: one the drain knows
    # is the person's own, so it reuses the row written here.
    entry = {
        "id": "q1",
        "content": _NEXT,
        "meta": {},
        rc.RESPONSIVE_KEY: True,
        "_directive_user_origin": True,
    }
    slot._queue.append(entry)
    rc.write_row_at_send(slot, entry)


def _steer(slot) -> None:
    slot._steer_segment_cut()


def _notice(slot) -> None:
    slot._steer_segment_cut(interrupted=False)


_CUTS = pytest.mark.parametrize("cut", [_queued_send, _steer, _notice, _cut_streamed_segment])


async def _run_with_stop_hook(on_stop):
    """One answered turn; *on_stop* is called with the slot while a Stop hook runs."""

    def _setup(ctx) -> None:
        class _Store:
            async def fire(self, event, *_args, **_kwargs):
                if event == HOOK_EVENT_STOP:
                    on_stop(ctx.slot)
                return []

        ctx.state._hook_store = _Store()

    record = await run_turn(TurnScript(events=[_TEXT, _END], setup=_setup), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    return record


@_CUTS
@pytest.mark.asyncio
async def test_reply_is_saved_once_when_a_row_lands_during_the_stop_hook(cut):
    kept: list[str] = []

    def _on_stop(slot) -> None:
        turn = slot._steer_segment_cut.args[0]
        cut(slot)
        kept.append(turn.assistant_text)

    record = await _run_with_stop_hook(_on_stop)
    for rows in (record.rows("assistant"), [r for r in record.window if r["role"] == "assistant"]):
        assert [row["content"] for row in rows].count(_REPLY) == 1, rows
    # What the rest of the turn reads as its answer is still there.
    assert kept == [_REPLY]


@pytest.mark.asyncio
async def test_a_send_during_the_stop_hook_lands_once_right_after_the_reply():
    record = await _run_with_stop_hook(_queued_send)
    tail = [(row["role"], row["content"]) for row in record.window][-3:]
    assert tail == [("user", "hello"), ("assistant", _REPLY), ("user", _NEXT)]


@_CUTS
@pytest.mark.asyncio
async def test_a_cut_while_the_reply_still_streams_saves_both_parts(cut):
    more = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Nothing else is pending.")
    script = TurnScript(events=[_TEXT, Do(lambda ctx: cut(ctx.slot)), more, _END])
    record = await run_turn(script, slot=_SLOT)
    saved = [row["content"] for row in record.window if row["role"] == "assistant"]
    assert saved == ["earlier answer", _REPLY, "Nothing else is pending."]
