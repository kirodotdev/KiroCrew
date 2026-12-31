"""A rewrite save must not keep a consolidation marker over rows it replaced.

``last_consolidated`` is an absolute row index: the consolidator reads
``messages[offset:]``. A rewind, regenerate or edit-and-resend saves an explicit
window snapshot. When that snapshot replaces a row below the marker while the
chat stays as long or longer, the save lowers the marker to the first replaced
row, so the replacement is read. A rewrite that keeps every row below the marker,
and an ordinary append save, keep it.
"""

from __future__ import annotations

import json

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.slot_persistence import metadata_line, transcript_merge
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.synthetic_credentials import github_classic

_EDIT = {"role": "user", "content": "edited request"}
_NOTE = {"role": "system", "content": "a restored note"}
_REPLY = {"role": "assistant", "content": "a regenerated reply"}


def _rows(pairs):
    out = []
    for i in range(pairs):
        out.append({"role": "user", "content": f"request {i}"})
        out.append({"role": "assistant", "content": f"reply to request {i}"})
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


def _rewrite(state, slot, snapshot):
    slot.messages = [dict(r) for r in snapshot]
    assert _save_slot_to_history(state, slot, messages=list(slot.messages))
    slot._dirty = False


def _unread(log, hkey):
    unread, total, _, _ = log.snapshot_for_consolidation(hkey)
    return [r.get("content") for r in unread], total


@pytest.mark.parametrize(
    "replacement",
    [[_NOTE, _EDIT], [_EDIT, _REPLY, _EDIT, _REPLY]],
    ids=["equal-length", "longer"],
)
def test_a_rewind_that_keeps_the_length_rereads_the_replaced_rows(tmp_path, replacement):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    _rewrite(state, slot, rows[:-2] + replacement)

    unread, total = _unread(log, hkey)
    assert total == len(rows) - 2 + len(replacement)
    assert log.consolidated_offset(hkey) == len(rows) - 2
    assert unread == [r["content"] for r in replacement]


def test_a_regenerate_of_the_last_reply_rereads_it(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    _rewrite(state, slot, rows[:-1] + [_REPLY])

    unread, total = _unread(log, hkey)
    assert total == len(rows)
    assert unread == [_REPLY["content"]]


def test_a_failed_rewrite_retried_by_the_flush_rereads_the_edit(tmp_path, monkeypatch):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    real_write = transcript_merge.write_payload
    calls = []

    def failing_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(transcript_merge, "write_payload", failing_once)
    slot.messages = [dict(r) for r in rows[:-1] + [_REPLY]]
    slot._pending_rewrite = True
    with pytest.raises(OSError):
        _save_slot_to_history(state, slot, messages=list(slot.messages))
    assert slot._pending_rewrite
    assert log.consolidated_offset(hkey) == len(rows)

    assert _save_slot_to_history(state, slot)

    assert len(calls) == 2
    assert not slot._pending_rewrite
    unread, _ = _unread(log, hkey)
    assert unread == [_REPLY["content"]]


def test_a_rewrite_above_the_marker_keeps_it(tmp_path):
    rows = _rows(20)
    marker = 30
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, marker)

    _rewrite(state, slot, rows[:-2] + [_NOTE, _EDIT])

    unread, total = _unread(log, hkey)
    assert log.consolidated_offset(hkey) == marker
    assert unread == [r["content"] for r in rows[marker:-2]] + [_NOTE["content"], _EDIT["content"]]


def test_an_unchanged_rewrite_keeps_the_marker_over_transient_and_redacted_rows(tmp_path):
    rows = _rows(20)
    rows[5]["content"] = f"your token is {github_classic()}"
    rows[5]["ts"] = "2026-01-15T09:00:00+00:00"
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    assert github_classic() not in log._path(hkey).read_text(encoding="utf-8")
    permission = {"role": "permission", "content": "allow the tool?"}

    _rewrite(state, slot, rows[:10] + [permission] + rows[10:] + [_EDIT])

    assert log.consolidated_offset(hkey) == len(rows)
    unread, _ = _unread(log, hkey)
    assert unread == [_EDIT["content"]]


def test_a_rewind_keeps_the_marker_over_a_row_whose_result_a_later_row_carries(tmp_path):
    """The rewrite puts the result on its tool row and takes it off the later one. Memory
    read both already, so neither is read again, and neither counts as dropped."""
    rows = [{**row, "meta": {"mid": f"m-{i}"}} for i, row in enumerate(_rows(4))]
    tool = {"role": "tool", "content": "Tool: run", "meta": {"mid": "m-t", "tool_call_id": "c"}}
    later = {"role": "assistant", "content": "it ran", "meta": {"mid": "m-later"}}
    state = _make_state(tmp_path)
    log = state.conversation_log
    slot = _ChatSlot("s1")
    slot.memory_mode = "persistent"
    slot.messages = [*rows, tool]
    assert _save_slot_to_history(state, slot)
    tool["meta"].update(done=True, output="outneedle")
    slot.messages += [later, dict(_EDIT, meta={"mid": "m-edit"})]
    slot._dirty = True
    assert _save_slot_to_history(state, slot)
    hkey = slot_history_key(slot)
    assert '"late": [{"mid": "m-t"' in log._path(hkey).read_text(encoding="utf-8")
    _, total, generation, _ = log.snapshot_for_consolidation(hkey)
    log.mark_consolidated(hkey, total - 1, generation)

    slot.messages = slot.messages[:-1]
    slot._pending_rewrite = True
    assert _save_slot_to_history(state, slot)

    assert '"late"' not in log._path(hkey).read_text(encoding="utf-8")
    assert _unread(log, hkey) == ([], total - 1)
    assert log.consolidated_offset(hkey) == total - 1
    [archive] = (log._dir / "archive").glob("*.jsonl")
    _head, *dropped = archive.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["content"] for line in dropped] == [_EDIT["content"]]


def test_an_append_save_keeps_the_marker_and_compares_nothing(tmp_path, monkeypatch):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    compared = []
    monkeypatch.setattr(
        metadata_line,
        "consolidated_rows_kept",
        lambda *a, **k: compared.append(1) or None,
        raising=False,
    )

    slot.messages = [dict(r) for r in rows] + [_EDIT]
    slot._dirty = True
    assert _save_slot_to_history(state, slot)

    assert compared == []
    assert log.consolidated_offset(hkey) == len(rows)
    unread, _ = _unread(log, hkey)
    assert unread == [_EDIT["content"]]
