"""A chat's rotated-archive rows leave memory once nothing has read them.

``read_rotated_messages`` keeps the parsed rows of a chat's archive so that a page read
or a Files-tab poll does not parse them again, and a long chat's archive is tens of MB
of rows. An entry unread for the transcript caches' idle time is dropped by the idle
sweep, and the next read parses the archive again and answers the same rows.
"""

from __future__ import annotations

import gc
import tracemalloc
from pathlib import Path

import pytest

from kiro_crew.history import ConversationLog
from kiro_crew.history_cache import _TRANSCRIPT_CACHE_IDLE_TTL, sweep_idle_caches

KEY = "dashboard:bot"
ROWS = 400
ROW_CHARS = 4000


def _held_bytes() -> int:
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


@pytest.fixture()
def rotated_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ConversationLog:
    """A chat whose first rows were size-rotated into archive segments."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 300_000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 50)
    log = ConversationLog(base_dir=tmp_path)
    for i in range(ROWS):
        log.append(KEY, "user" if i % 2 == 0 else "assistant", f"row {i:05d} " + "x" * ROW_CHARS)
    return log


def test_an_idle_archive_is_not_kept_and_reads_back_the_same_rows(
    rotated_log: ConversationLog,
) -> None:
    stem = rotated_log._path(KEY).stem
    projection = rotated_log._read_projection
    chat = [row["content"] for row in rotated_log.read_messages_chained_full(KEY)]
    assert len(chat) == ROWS
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    try:
        baseline = _held_bytes()
        rows = projection.read_rotated_messages(stem)
        archived = [row["content"] for row in rows]
        del rows
        # The archive is the chat's oldest rows, and the live file still holds the rest.
        assert 0 < len(archived) < ROWS
        assert archived == chat[: len(archived)]
        # Each cached row holds at least its text; half of it is a safe floor.
        floor = len(archived) * ROW_CHARS // 2
        del archived
        held_while_cached = _held_bytes() - baseline
        assert stem in projection._rotated_cache
        assert held_while_cached > floor

        # One second past the TTL after the entry's own stamp, so no reading of the
        # real clock decides that it is idle. A cache that stamps nothing is one the
        # idle sweep cannot drop from, which the next assertion then reports.
        stamp = getattr(projection._rotated_cache, "_stamps", {}).get(stem, 0.0)
        later = stamp + _TRANSCRIPT_CACHE_IDLE_TTL + 1
        sweep_idle_caches(now=later)
        assert stem not in projection._rotated_cache
        held_after_idle = _held_bytes() - baseline
        assert (
            held_after_idle < held_while_cached // 4
        ), f"rotated rows still held after the idle time: {held_after_idle} of {held_while_cached} B"
    finally:
        if not was_tracing:
            tracemalloc.stop()

    again = [row["content"] for row in projection.read_rotated_messages(stem)]
    assert again and again == chat[: len(again)]
