"""A slot-detail page reads the suffix of its transcript once for each state of the file.

``_bounded_slot_page`` merges the disk rows after the frozen prefix with the
slot's window. What it read of them is kept (``slot_kept_rows``), so while the
file stays as it was the page decodes no suffix row. The page is compared with
the one that a read of the file gives for the same window.
"""

from __future__ import annotations

from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew import history_settled
from kiro_crew.dashboard import chat_handlers, slot_kept_rows
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

LIMIT = 20
ROWS = 60


def _saved_chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, id_less: bool = False) -> Any:
    """A saved chat whose window holds every row: an answered approval and a turn end
    halfway, rows the merge never serves, and an approval waiting last."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    # Read long after the last write, in 2096, so what is read may be kept.
    monkeypatch.setattr(history_settled, "now_ns", lambda: 4 * 10**18)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("long")
    for i in range(ROWS):
        slot.append("user" if i % 2 == 0 else "assistant", f"row {i}", mint_mid=not id_less)
        if i == ROWS // 2:
            slot.append("permission", "earlier?", '{"resolved": "allow"}')
            slot.append("done", "")
    slot.append("permission", "allow?", "msg msg-perm")
    slot.drain()
    _save_slot_to_history(state, slot, force=True)
    slot._dirty = False
    return state, slot


def _reads(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The row limit of every transcript page read from here on."""
    limits: list[int] = []
    real = state.conversation_log.read_messages_chained_page

    def recording(key: str, *, limit: int, **kwargs: Any) -> Any:
        limits.append(limit)
        return real(key, limit=limit, **kwargs)

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_page", recording)
    return limits


def _newest_page(state: Any, slot: Any, *, rotated: bool = False) -> Any:
    return chat_handlers._bounded_slot_page(
        state.conversation_log,
        slot,
        slot_history_key(slot),
        limit=LIMIT,
        before=None,
        snapshot=chat_handlers._snapshot_slot_window(slot),
        durable_prefix_count=chat_handlers._durable_prefix_counter(slot),
        prompt_above=True,
        rotated=rotated,
    )


@pytest.mark.parametrize(
    ("another_writer", "id_less", "rotated"),
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
    ids=["saved", "another-writer", "rows-without-ids", "rotated"],
)
def test_the_suffix_of_a_file_is_read_once(tmp_path, monkeypatch, another_writer, id_less, rotated):
    state, slot = _saved_chat(tmp_path, monkeypatch, id_less=id_less)
    newest = "allow?"
    if another_writer:
        newest = "from another writer"
        state.conversation_log.append(slot_history_key(slot), "assistant", newest)
    limits = _reads(state, monkeypatch)

    page = _newest_page(state, slot, rotated=rotated)

    assert len(limits) == 2 and limits[1] >= ROWS, "the suffix is read"
    assert newest in [m["content"] for m in page[0]]
    limits.clear()
    assert _newest_page(state, slot, rotated=rotated) == page
    assert limits == [0], "the same file is read again"
    slot_kept_rows.clear()
    assert _newest_page(state, slot, rotated=rotated) == page
