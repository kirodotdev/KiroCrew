"""A slot-detail page whose transcript is the slot's own last save reads no suffix row.

``_bounded_slot_page`` merges the disk rows after the frozen prefix with the
slot's window. While the file is exactly what the slot's last save wrote, the
merge takes those rows from the window (``slot_saved_suffix.suffix_rows``), so
the page decodes no suffix row. Any other case has its suffix read. The page
is compared with the one the read gives for the same window once the slot's
append basis is dropped.
"""

from __future__ import annotations

from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_handlers, slot_saved_suffix
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

LIMIT = 20
ROWS = 60


def _saved_chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, id_less: bool = False) -> Any:
    """A saved chat whose window holds every row: an answered approval and a turn end
    halfway, rows the merge never serves, and an approval waiting last."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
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


def test_a_chat_saved_as_its_window_reads_no_suffix_row(tmp_path, monkeypatch):
    state, slot = _saved_chat(tmp_path, monkeypatch)
    assert slot._disk_older_count == 0
    limits = _reads(state, monkeypatch)

    page = _newest_page(state, slot)

    assert limits == [0, 0], "only the total probe and the revision pin, no row"
    rows, total, has_more, start, plan = page
    assert [m["content"] for m in rows][-2:] == [f"row {ROWS - 1}", "allow?"]
    assert (total, has_more, start) == (ROWS + 1, True, ROWS + 1 - LIMIT)
    assert plan is not None and plan[0] is not None

    limits.clear()
    slot._append_basis = None
    assert _newest_page(state, slot) == page
    assert limits == [0, ROWS], "the read decodes every suffix row"


def test_a_turn_end_after_the_save_reads_no_suffix_row(tmp_path, monkeypatch):
    """A turn appends its ``done`` row after its last save; no save writes it."""
    state, slot = _saved_chat(tmp_path, monkeypatch)
    slot.append("done", "")
    limits = _reads(state, monkeypatch)

    page = _newest_page(state, slot)

    assert limits == [0, 0], "only the total probe and the revision pin, no row"
    limits.clear()
    slot._append_basis = None
    assert _newest_page(state, slot) == page
    assert limits == [0, ROWS], "the read decodes every suffix row"


def _append_unsaved_row(state: Any, slot: Any) -> None:
    slot.append("user", "not saved yet")


def _append_elsewhere(state: Any, slot: Any) -> None:
    state.conversation_log.append(slot_history_key(slot), "assistant", "from another writer")


def _edit_newest_row(state: Any, slot: Any) -> None:
    slot.messages[ROWS - 1]["content"] = "edited after the save"


@pytest.mark.parametrize(
    ("change", "id_less", "rotated"),
    [
        (_append_elsewhere, False, False),
        (_append_unsaved_row, False, False),
        (_edit_newest_row, False, False),
        (None, True, False),
        (None, False, True),
    ],
    ids=["another-writer", "row-after-save", "row-edited", "rows-without-ids", "rotated"],
)
def test_any_other_file_reads_and_merges_the_suffix(
    tmp_path, monkeypatch, change, id_less, rotated
):
    state, slot = _saved_chat(tmp_path, monkeypatch, id_less=id_less)
    if change is not None:
        change(state, slot)
    limits = _reads(state, monkeypatch)

    page = _newest_page(state, slot, rotated=rotated)

    assert len(limits) == 2 and limits[1] >= ROWS, "the suffix is read"
    if change is _append_elsewhere:
        assert "from another writer" in [m["content"] for m in page[0]]
    slot._append_basis = None
    assert _newest_page(state, slot, rotated=rotated) == page


def test_rows_without_ids_read_the_suffix_without_hashing_the_window(tmp_path, monkeypatch):
    """A missing id rules the window out on its own, so no window row is digested."""
    state, slot = _saved_chat(tmp_path, monkeypatch, id_less=True)
    assert slot._append_basis is not None, "the save left the basis the page checks"
    digested: list[int] = []
    real = slot_saved_suffix.row_digests

    def counting(window: list[dict]) -> list[bytes]:
        digested.append(len(window))
        return real(window)

    monkeypatch.setattr(slot_saved_suffix, "row_digests", counting)
    limits = _reads(state, monkeypatch)

    _newest_page(state, slot)

    assert len(limits) == 2 and limits[1] >= ROWS, "the suffix is read"
    assert digested == [], "no window row is hashed"
