"""A rewind save must not leave the memory consolidation marker past its rows.

``last_consolidated`` is an absolute row index: the consolidator reads
``messages[offset:]``. A rewind saves an explicit window snapshot (a
``rewrite``). When that leaves fewer rows than the marker counts, every row the
person writes next would read as already consolidated until the chat passes the
old length, so the save resets the marker to 0, as ``mark_consolidated`` does
for an offset past the current count. A transient row in the window is never
written, so it does not count. A marker at or below the rows written stays.
"""

from __future__ import annotations

from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot

_EDIT = {"role": "user", "content": "edited request"}


def _rows(n, tag="request"):
    out = []
    for i in range(n):
        out.append({"role": "user", "content": f"{tag} {i}"})
        out.append({"role": "assistant", "content": f"reply to {tag} {i}"})
    return out


def _consolidated_chat(tmp_path, rows, marker):
    state = _make_state(tmp_path)
    log = state.conversation_log
    slot = _ChatSlot("s1")
    slot.memory_mode = "persistent"
    slot.messages = [dict(r) for r in rows]
    assert _save_slot_to_history(state, slot)
    slot._dirty = False
    hkey = slot_history_key(slot)
    _, total, generation, _ = log.snapshot_for_consolidation(hkey)
    assert total == len(rows)
    log.mark_consolidated(hkey, marker, generation)
    assert log.consolidated_offset(hkey) == marker
    return log, state, slot, hkey


def _rewind(state, slot, snapshot):
    slot.messages = [dict(r) for r in snapshot]
    assert _save_slot_to_history(state, slot, messages=list(slot.messages))
    slot._dirty = False


def _continue(state, slot, new_rows):
    slot.messages = [dict(r) for r in slot.messages] + [dict(r) for r in new_rows]
    assert _save_slot_to_history(state, slot)
    slot._dirty = False


def test_rewind_below_the_marker_leaves_new_rows_unconsolidated(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    kept = rows[:6]
    new_rows = _rows(10, tag="new topic")

    _rewind(state, slot, kept + [_EDIT])
    _continue(state, slot, new_rows)

    unread, total, _, _ = log.snapshot_for_consolidation(hkey)
    assert total == len(kept) + 1 + len(new_rows)
    assert log.consolidated_offset(hkey) == 0
    assert len(unread) == total


def test_a_transient_row_does_not_count_as_written(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    kept = rows[:-2]
    permission = {"role": "permission", "content": "allow the tool?"}

    _rewind(state, slot, kept + [_EDIT, permission])

    unread, total, _, _ = log.snapshot_for_consolidation(hkey)
    assert total == len(kept) + 1
    assert log.consolidated_offset(hkey) == 0
    assert len(unread) == total


def test_rewind_above_the_marker_keeps_it(tmp_path):
    rows = _rows(20)
    marker = 4
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, marker)
    kept = rows[:6]
    new_rows = _rows(10, tag="new topic")

    _rewind(state, slot, kept + [_EDIT])
    _continue(state, slot, new_rows)

    unread, total, _, _ = log.snapshot_for_consolidation(hkey)
    assert total == len(kept) + 1 + len(new_rows)
    assert log.consolidated_offset(hkey) == marker
    assert len(unread) == total - marker
