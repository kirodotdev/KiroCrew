"""A dashboard save over a transcript row that is not UTF-8 lands, keeping the original.

The save composes from reads that decode strictly, so it first repairs the file
through the history store's compaction, which keeps a byte-exact copy.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog

ROWS = 600


def _make_state(tmp_path: Path) -> DashboardState:
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.remove = AsyncMock()
    return DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )


def test_a_save_after_restore_over_a_bad_byte_lands(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    path = tmp_path / "dashboard_bad.jsonl"
    head = {"_type": "metadata", "created_at": "2026-03-23T10:00:00", "title": "bad"}
    lines = [json.dumps(head).encode()]
    for i in range(ROWS):
        role = "user" if i % 2 == 0 else "assistant"
        lines.append(json.dumps({"role": role, "content": f"m{i}", "ts": f"t{i:04d}"}).encode())
    lines[10] = lines[10].replace(b'"m9"', b'"m\xff9"')
    path.write_bytes(b"\n".join(lines) + b"\n")
    original = path.read_bytes()
    state = _make_state(tmp_path)
    slot = cp._rehydrate_slot_from_history(state, "bad")
    assert slot is not None

    slot.append("user", "new", "msg msg-u", ts="t9999")
    slot.drain()
    assert cp._save_slot_to_history(state, slot, force=True) is not False

    contents = [m["content"] for m in state.conversation_log._read_messages("dashboard:bad")]
    assert contents[9] == "m\ufffd9" and contents[-1] == "new" and len(contents) == ROWS + 1
    path.read_bytes().decode("utf-8")
    copies = sorted(attachments_dir(tmp_path, path.stem).glob("transcript.undecodable-*"))
    # The restore rewrote line 0 (its tab binding); every row's bytes are kept.
    assert [c.read_bytes().split(b"\n", 1)[1] for c in copies] == [original.split(b"\n", 1)[1]]


def test_the_post_rotation_prefix_count_reads_past_a_bad_byte(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.slot_persistence import write_guards

    path = tmp_path / "dashboard_rot.jsonl"
    head = json.dumps({"_type": "metadata", "rotation_generation": 2}).encode()
    rows = [
        json.dumps({"role": "user", "content": "old", "ts": "t0"}).encode(),
        json.dumps({"role": "user", "content": "aXb", "ts": "t1"})
        .encode()
        .replace(b"aXb", b"a\xffb"),
        json.dumps({"role": "user", "content": "kept", "ts": "t2"}).encode(),
    ]
    path.write_bytes(b"\n".join([head, *rows]) + b"\n")
    window = [{"role": "user", "content": "kept", "ts": "t2"}]
    slot = SimpleNamespace(_disk_window_len=1)

    count = write_guards.prefix_rows_after_rotation(
        slot, path, {"_type": "metadata", "rotation_generation": 2}, 1, window
    )

    assert count == 2


def test_a_row_broken_after_restore_does_not_double_the_window(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    path = tmp_path / "dashboard_brk.jsonl"
    head = {"_type": "metadata", "created_at": "2026-03-23T10:00:00", "title": "brk"}
    lines = [json.dumps(head).encode()]
    for i in range(ROWS):
        role = "user" if i % 2 == 0 else "assistant"
        lines.append(json.dumps({"role": role, "content": f"m{i}", "ts": f"t{i:04d}"}).encode())
    path.write_bytes(b"\n".join(lines) + b"\n")
    state = _make_state(tmp_path)
    slot = cp._rehydrate_slot_from_history(state, "brk")
    assert slot is not None
    # A row older than the window breaks on disk: its JSON is cut by a bad byte.
    data = path.read_bytes()
    path.write_bytes(data.replace(b'"content": "m4", "ts": "t0004"}', b'"content": "m4\xff', 1))

    slot.append("user", "new", "msg msg-u", ts="t9999")
    slot.drain()
    assert cp._save_slot_to_history(state, slot, force=True) is not False

    contents = [m["content"] for m in state.conversation_log._read_messages("dashboard:brk")]
    assert len(contents) == len(set(contents))
    assert contents[-1] == "new"
