"""``ConversationLog.read_newest_first``: the paged newest-first read gives the full read's rows."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from kiro_crew import context, history_cache
from kiro_crew.history import ConversationLog
from kiro_crew.history_projection_reads import TranscriptReadProjection

KEY = "dashboard:long"


def _log(tmp_path: Path, n: int) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    for i in range(n):
        role = ("user", "assistant", "inject", "tool")[i % 4]
        log.append(KEY, role, "/clear" if i == n // 2 and role == "user" else f"row {i}")
    log._msg_cache.clear()
    return log


@pytest.fixture
def paged(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Treat every transcript as too big to cache; count the page reads."""
    monkeypatch.setattr(history_cache, "_TRANSCRIPT_CACHE_MAX_BYTES", 1)
    pages: list[int] = []
    real = TranscriptReadProjection._read_message_range

    def counted(self, key, start, end, index, **how):
        pages.append(end - start)
        return real(self, key, start, end, index, **how)

    monkeypatch.setattr(TranscriptReadProjection, "_read_message_range", counted)
    return pages


def test_the_paged_read_gives_the_full_read_reversed(tmp_path: Path, paged: list[int]) -> None:
    log = _log(tmp_path, 1500)
    full = list(reversed(log._read_messages(KEY)))
    log._msg_cache.clear()
    assert log.read_newest_first(KEY, list) == full
    assert len(paged) > 1, "the read went through the pages"


def test_a_consumer_that_stops_early_decodes_only_the_newest_page(
    tmp_path: Path, paged: list[int]
) -> None:
    log = _log(tmp_path, 1500)
    newest = log.read_newest_first(KEY, lambda rows: list(itertools.islice(rows, 5)))
    assert [r["content"] for r in newest] == [f"row {i}" for i in range(1499, 1494, -1)]
    assert len(paged) == 1


@pytest.mark.parametrize("exclude", [0, 3])
def test_replay_and_recall_match_the_full_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exclude: int
) -> None:
    log = _log(tmp_path, 1500)
    before = (
        context._replay_rows(log, KEY, exclude_last_n=exclude),
        context._recall_rows(log, KEY, conv_max=20, exclude_last_n=exclude),
        context.build_cancelled_turn_preamble(log, KEY),
    )
    monkeypatch.setattr(history_cache, "_TRANSCRIPT_CACHE_MAX_BYTES", 1)
    log._msg_cache.clear()
    after = (
        context._replay_rows(log, KEY, exclude_last_n=exclude),
        context._recall_rows(log, KEY, conv_max=20, exclude_last_n=exclude),
        context.build_cancelled_turn_preamble(log, KEY),
    )
    assert after == before
    assert before[0], "the replay holds the rows after the clear"


@pytest.mark.parametrize("exclude", [0, 2, 5000])
def test_provenance_reads_only_the_newest_page_and_matches_the_full_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exclude: int
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    for i in range(1500):
        role = ("user", "assistant", "tool", "notice")[i % 4]
        log.append(KEY, role, f"row {i}", source_thread="t1" if i % 3 else "")
    log._msg_cache.clear()
    before = log.recent_with_provenance(KEY, exclude_last_n=exclude)
    monkeypatch.setattr(history_cache, "_TRANSCRIPT_CACHE_MAX_BYTES", 1)
    pages: list[int] = []
    real = TranscriptReadProjection._read_message_range

    def counted(self, key, start, end, index, **how):
        pages.append(end - start)
        return real(self, key, start, end, index, **how)

    monkeypatch.setattr(TranscriptReadProjection, "_read_message_range", counted)
    monkeypatch.setattr(
        TranscriptReadProjection,
        "_read_messages_locked",
        lambda *a, **k: pytest.fail("provenance parsed the whole transcript"),
    )
    log._msg_cache.clear()
    assert log.recent_with_provenance(KEY, exclude_last_n=exclude) == before
    if exclude < 1500:
        assert len(before) == 3
        assert len(pages) == 1, "only the newest page was decoded"


def test_a_file_the_index_cannot_frame_goes_to_the_full_read(
    tmp_path: Path, paged: list[int]
) -> None:
    log = _log(tmp_path, 10)
    path = log._path(KEY)
    # A bare CR inside a line: the full read's splitlines() breaks it there.
    path.write_bytes(path.read_bytes() + b'{"role": "user", "content": "a"}\r{"role": "user"}\n')
    log._msg_cache.clear()
    full = list(reversed(log._read_messages(KEY)))
    log._msg_cache.clear()
    assert log.read_newest_first(KEY, list) == full


@pytest.mark.parametrize("tail", [b"", b'{"role": "user", "content": "a"}\r{"role": "user"}\n'])
def test_the_streamed_oldest_first_read_gives_the_full_read(
    tmp_path: Path, paged: list[int], tail: bytes
) -> None:
    log = _log(tmp_path, 1500)
    path = log._path(KEY)
    path.write_bytes(path.read_bytes() + tail)
    log._msg_cache.clear()
    full = list(log._read_messages(KEY))
    log._msg_cache.clear()
    assert log.read_oldest_first(KEY, list) == full
    assert log.read_oldest_first(KEY, list, chained=True) == full
    assert paged == [], "the stream decodes no index page"
