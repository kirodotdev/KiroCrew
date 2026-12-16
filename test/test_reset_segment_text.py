"""``_reset_segment_text`` empties a turn's streamed text and ends its deferred cut.

``turn._deferred_cut_text`` records the segment a tool call or approval prompt deferred its
cut over. A compaction terminal keeps the pending text only when it starts with that record,
so a record that outlives the text it describes makes the terminal drop the answer streamed
after it. The helper clears the reply text, the record and the slot's raw segment copy together.
"""

from __future__ import annotations

from chat_runner_coverage_helpers import _slot

from kiro_crew.dashboard.chat_turn import segment_flush
from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

_SEGMENT = "Here is the script:\n```python\nprint(1)\n"


def _turn_with_open_segment():
    slot = _slot()
    segment_flush._accumulate_segment_raw(slot, _SEGMENT, _SEGMENT, ())
    turn = _ChatTurn.__new__(_ChatTurn)
    turn.slot = slot
    turn.assistant_text = _SEGMENT
    turn._deferred_cut_text = _SEGMENT
    return turn


def test_the_reset_empties_the_text_the_record_and_the_raw_copy():
    turn = _turn_with_open_segment()
    assert turn.slot.segment_raw_text == _SEGMENT

    segment_flush._reset_segment_text(turn)

    assert turn.assistant_text == ""
    assert turn._deferred_cut_text == ""
    assert turn.slot.segment_raw_text == ""
