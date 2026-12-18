"""A pre-migration Slack transcript's size-rotated rows are read under its own stem.

``ConversationLog._path`` serves ``slack:<ts>`` from the bare ``<ts>.jsonl`` a
thread that predates the canonical key still logs in, and size rotation names the
archive segments after that PHYSICAL stem (``history_rewrite._maybe_rotate``
passes ``path.stem``). Every reader of the rotated head must therefore look under
the same stem; ``append_if_absent(include_rotated=True)`` already does. The
pagination corpus (``read_messages_chained_full``, scroll-back and fork), its
rotated half, the guarded derivation read export and ``get_chat_session`` use
(``derive_messages_chained_full_with_keys``) and the archived-row count of a
newest-page read (``rotated_row_count``) must find those segments, or the live
tail is served as the whole conversation.

Counts rows, not time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.history as history
from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_text import rotated_row_count

TS = "1712345678.123456"
KEY = f"slack:{TS}"


@pytest.mark.parametrize("rows", [60, 200])
def test_rotated_rows_of_a_legacy_slack_transcript_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: int
) -> None:
    # A thread from before the slack:<ts> migration: only the bare file exists.
    (tmp_path / f"{TS}.jsonl").write_text(
        json.dumps({"_type": "metadata", "created_at": "2026-08-01T00:00:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    # Small budget so a few dozen appends rotate, as 10 MB would in real use.
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 6_000)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 20)
    log = ConversationLog(tmp_path)
    assert log._path(KEY).name == f"{TS}.jsonl"
    for i in range(rows):
        log.append(KEY, "user" if i % 2 == 0 else "assistant", f"row {i:04d} " + "x" * 120)

    archive = tmp_path / history.ARCHIVE_DIR_NAME
    assert sorted(archive.glob(f"{TS}__*.jsonl")), "rotation wrote no segment under the bare stem"

    live = log.read_messages(KEY)
    assert len(live) < rows  # the head really was rotated out

    fresh = ConversationLog(tmp_path)
    rotated = fresh.read_rotated_messages(KEY)
    full = fresh.read_messages_chained_full(KEY)
    contents = [m["content"].split(" ")[1] for m in full]
    assert len(rotated) == rows - len(live), (
        f"read_rotated_messages({KEY!r}) returned {len(rotated)} rows; "
        f"{rows - len(live)} were rotated into {TS}__*.jsonl"
    )
    assert len(full) == rows, f"the paging corpus holds {len(full)} of {rows} rows"
    assert contents == [f"{i:04d}" for i in range(rows)]

    derived, _keys = ConversationLog(tmp_path).derive_messages_chained_full_with_keys(KEY)
    assert [m["content"].split(" ")[1] for m in derived] == [f"{i:04d}" for i in range(rows)]

    # The full read above recorded the archive's row count; a newest-page read
    # takes the count from that record, by the live file's own stem.
    assert rotated_row_count(tmp_path, KEY, fresh._path(KEY)) == rows - len(live)


def test_a_slack_transcript_that_never_rotated_reads_its_live_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / f"{TS}.jsonl").write_text(
        json.dumps({"_type": "metadata", "created_at": "2026-08-01T00:00:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    log = ConversationLog(tmp_path)
    for i in range(5):
        log.append(KEY, "user", f"row {i:04d}")

    fresh = ConversationLog(tmp_path)
    assert fresh.read_rotated_messages(KEY) == []
    assert [m["content"] for m in fresh.read_messages_chained_full(KEY)] == [
        f"row {i:04d}" for i in range(5)
    ]
    assert rotated_row_count(tmp_path, KEY, fresh._path(KEY)) == 0
