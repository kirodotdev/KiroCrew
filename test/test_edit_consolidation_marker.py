"""An edit save must not keep a consolidation marker over rows it replaced.

``last_consolidated`` is an absolute row index: the consolidator reads
``messages[offset:]``. An edit (rewind, regenerate, edit-and-resend) saves an
explicit window snapshot. When it replaces a row below the marker while the
chat stays as long or longer, keeping the marker would read the replacement as
already consolidated, so the save clamps it to the first row the payload
changes. An edit that keeps every row below the marker keeps the marker.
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


def _edit(state, slot, snapshot):
    slot.messages = [dict(r) for r in snapshot]
    assert _save_slot_to_history(state, slot, messages=list(slot.messages))
    slot._dirty = False


def _disk_rows(log, hkey):
    return log._path(hkey).read_text(encoding="utf-8").splitlines()


def _unread(log, hkey):
    unread, total, _, _ = log.snapshot_for_consolidation(hkey)
    return [r.get("content") for r in unread], total


def test_rewind_to_an_equal_length_rereads_the_edit(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    _edit(state, slot, rows[:-2] + [_NOTE, _EDIT])

    unread, total = _unread(log, hkey)
    assert total == len(rows)
    assert log.consolidated_offset(hkey) == len(rows) - 2
    assert unread == [_NOTE["content"], _EDIT["content"]]


def test_rewind_to_a_greater_length_rereads_the_edit(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    _edit(state, slot, rows[:-2] + [_EDIT, _REPLY, _EDIT, _REPLY])

    unread, total = _unread(log, hkey)
    assert total == len(rows) + 2
    assert unread.count(_EDIT["content"]) == 2
    assert _EDIT["content"] in unread


def test_regenerate_of_the_last_reply_rereads_it(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    _edit(state, slot, rows[:-1] + [_REPLY])

    unread, _ = _unread(log, hkey)
    assert unread == [_REPLY["content"]]


def test_a_reply_edited_in_place_is_reread(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    snapshot = [dict(r) for r in rows]
    snapshot[-1]["content"] = _REPLY["content"]
    _edit(state, slot, snapshot)

    unread, _ = _unread(log, hkey)
    assert _REPLY["content"] in unread


def test_a_failed_edit_save_retried_by_the_flush_rereads_the_edit(tmp_path, monkeypatch):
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

    assert not slot._pending_rewrite
    unread, _ = _unread(log, hkey)
    assert unread == [_REPLY["content"]]


def test_an_edit_above_the_marker_keeps_it(tmp_path):
    rows = _rows(20)
    marker = 30
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, marker)

    _edit(state, slot, rows[:-2] + [_NOTE, _EDIT])

    unread, total = _unread(log, hkey)
    assert log.consolidated_offset(hkey) == marker
    assert len(unread) == total - marker


def test_an_unchanged_rewrite_keeps_the_marker_despite_transient_and_redacted_rows(tmp_path):
    rows = _rows(20)
    rows[5]["content"] = f"your token is {github_classic()}"
    rows[5]["ts"] = "2026-01-15T09:00:00+00:00"
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    assert github_classic() not in "".join(_disk_rows(log, hkey))
    permission = {"role": "permission", "content": "allow the tool?"}

    _edit(state, slot, rows[:10] + [permission] + rows[10:] + [_EDIT])

    assert log.consolidated_offset(hkey) == len(rows)
    unread, _ = _unread(log, hkey)
    assert unread == [_EDIT["content"]]


def test_an_append_save_does_not_compare_rows(tmp_path, monkeypatch):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    compared = []
    monkeypatch.setattr(
        metadata_line, "consolidated_rows_kept", lambda *a, **k: compared.append(1) or None
    )

    slot.messages = [dict(r) for r in rows] + [_EDIT]
    slot._dirty = True
    assert _save_slot_to_history(state, slot)

    assert compared == []
    assert log.consolidated_offset(hkey) == len(rows)


def test_a_steady_save_keeps_the_marker(tmp_path):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))

    slot.messages = [dict(r) for r in rows] + [_EDIT]
    slot._dirty = True
    assert _save_slot_to_history(state, slot)

    assert log.consolidated_offset(hkey) == len(rows)
    unread, _ = _unread(log, hkey)
    assert unread == [_EDIT["content"]]


def test_a_row_changed_while_the_save_runs_is_judged_as_written(tmp_path, monkeypatch):
    rows = _rows(20)
    log, state, slot, hkey = _consolidated_chat(tmp_path, rows, len(rows))
    real_build = metadata_line.build_full_line

    def build_after_a_change(*args, **kwargs):
        kwargs["window"][3]["content"] = "changed while the save ran"
        return real_build(*args, **kwargs)

    monkeypatch.setattr(metadata_line, "build_full_line", build_after_a_change)
    _edit(state, slot, rows + [_EDIT])

    assert log.consolidated_offset(hkey) == 3
    unread, _ = _unread(log, hkey)
    assert unread[0] == "changed while the save ran"


@pytest.mark.parametrize("stored", ["40", 40.0])
def test_a_marker_stored_as_another_number_type_is_clamped(tmp_path, stored):
    path = tmp_path / "t.jsonl"
    rows = [{"role": "user", "content": f"row {i}"} for i in range(40)]
    path.write_text("".join(f"{json.dumps(r)}\n" for r in rows), encoding="utf-8")
    replaced = rows[:-1] + [{"role": "user", "content": "replaced"}]
    payload = '{"_type": "metadata"}\n' + "".join(f"{json.dumps(r)}\n" for r in replaced)

    assert metadata_line.consolidated_rows_kept(path, stored, payload, 0) == 39
    assert (
        metadata_line.consolidated_rows_kept(path, stored, payload[: payload.rindex("{")], 0) == 39
    )
