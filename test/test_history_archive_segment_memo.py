"""A refold reads each unchanged archive segment once: the parsed rows are held by the segment's stat."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from kiro_crew import history_archive_text
from kiro_crew.dashboard.host_sandbox_refusal import is_refusal_row
from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_text import row_identity


@pytest.fixture(autouse=True)
def _small_rotation():
    # Rotate after a few short lines so a chat has several archive segments. The memo
    # starts empty each test through the _reset_history_archive_segment_memo guard in
    # conftest_resets.py, which clears the module globals before and after every test,
    # so these tests exercise the real memo rather than a private stand-in.
    with (
        mock.patch("kiro_crew.history._SESSION_MAX_BYTES", 400),
        mock.patch("kiro_crew.history._SESSION_KEEP_LINES", 3),
    ):
        yield


def _rotated_log(base: Path) -> ConversationLog:
    log = ConversationLog(base_dir=base)
    for i in range(20):
        log.append("alpha", "user", f"filler message number {i:02d} with enough text to rotate")
    log.append("alpha", "assistant", "an assistant reply")
    assert len(history_archive_text.rotated_segment_paths(base, "alpha")) >= 2
    return log


def _count_segment_reads(monkeypatch) -> list[Path]:
    """Every call to the per-segment record reader, by path (counted, never timed)."""
    opened: list[Path] = []
    real = history_archive_text.bounded_records

    def counting(handle, path, **kwargs):
        opened.append(Path(path))
        return real(handle, path, **kwargs)

    monkeypatch.setattr(history_archive_text, "bounded_records", counting)
    return opened


def _uncached_scan(base: Path, key: str, roles=None) -> list[tuple[str | bytes, str]]:
    """The scan as it was before the memo: open and parse every segment, every time."""
    out: list[tuple[str | bytes, str]] = []
    earlier: set[str | bytes] = set()
    for path in history_archive_text.rotated_segment_paths(base, key):
        this_segment: set[str | bytes] = set()
        lines = path.read_text(encoding="utf-8").splitlines()
        try:
            header = json.loads(lines[0])
        except ValueError:
            continue
        if not isinstance(header, dict) or header.get("reason") != "rotate":
            continue
        for line in lines[1:]:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or "_type" in row or is_refusal_row(row):
                continue
            if roles is not None and str(row.get("role", "")).lower() not in roles:
                continue
            content = row.get("content")
            if isinstance(content, str) and content:
                identity = row_identity(row, line)
                this_segment.add(identity)
                if identity not in earlier:
                    out.append((identity, content))
        earlier |= this_segment
    return out


def test_a_second_fold_reads_each_unchanged_segment_once_in_total(tmp_path, monkeypatch):
    _rotated_log(tmp_path)
    segments = history_archive_text.rotated_segment_paths(tmp_path, "alpha")
    opened = _count_segment_reads(monkeypatch)

    first = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))
    second = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))

    assert sorted(opened) == sorted(
        segments
    ), "each of the N segments is read once across both folds"
    assert second == first


def test_a_live_append_refold_reads_no_unchanged_segment_again(tmp_path, monkeypatch):
    log = _rotated_log(tmp_path)
    segments = set(history_archive_text.rotated_segment_paths(tmp_path, "alpha"))
    opened = _count_segment_reads(monkeypatch)

    first = list(log._iter_message_texts("alpha"))
    assert segments <= set(opened)
    opened.clear()

    log.append("alpha", "user", "one more live row")
    second = list(log._iter_message_texts("alpha"))

    assert second == first + ["one more live row"]
    assert not (set(opened) & segments)


@pytest.mark.parametrize("roles", [None, {"user"}, {"assistant"}, {"tool"}])
def test_the_rows_yielded_match_the_uncached_scan_cold_and_warm(tmp_path, roles):
    _rotated_log(tmp_path)
    expected = _uncached_scan(tmp_path, "alpha", roles)
    assert bool(expected) == (roles is None or roles == {"user"})

    cold = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha", roles=roles))
    warm = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha", roles=roles))

    assert cold == expected
    assert warm == expected


def test_a_rewritten_segment_is_read_again_and_the_others_are_not(tmp_path, monkeypatch):
    _rotated_log(tmp_path)
    segments = history_archive_text.rotated_segment_paths(tmp_path, "alpha")
    changed = segments[-1]
    list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))
    opened = _count_segment_reads(monkeypatch)

    with changed.open("ab") as handle:
        handle.write(b'{"role": "user", "content": "a row appended to the segment"}\n')
    after = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))

    assert opened == [changed]
    assert after == _uncached_scan(tmp_path, "alpha")
    assert after[-1][1] == "a row appended to the segment"


def test_a_segment_too_big_for_the_memo_is_not_kept(tmp_path, monkeypatch):
    _rotated_log(tmp_path)
    segments = history_archive_text.rotated_segment_paths(tmp_path, "alpha")
    monkeypatch.setattr(history_archive_text, "_SEGMENT_MEMO_MAX_BYTES", 1, raising=False)
    opened = _count_segment_reads(monkeypatch)

    first = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))
    second = list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))

    assert second == first == _uncached_scan(tmp_path, "alpha")
    assert sorted(opened) == sorted(segments + segments)
    # An over-cap segment is dropped mid-read and never cached, so the memo stays empty
    # and holds no segment-sized accumulator.
    assert len(history_archive_text._segment_memo) == 0
    assert history_archive_text._segment_memo.total_weight() == 0


def test_an_empty_segment_parse_is_not_memoized(tmp_path):
    # A rewrite publishes a `reason="compact"` archive; it parses to no searchable rows.
    # Such a segment must not leave a zero-cost memo entry, or one per compact segment
    # would accumulate below the byte ceiling and never evict.
    seg = tmp_path / "compact-segment.jsonl"
    seg.write_text(
        '{"reason": "compact"}\n{"role": "user", "content": "ignored, not a rotate segment"}\n',
        encoding="utf-8",
    )
    assert tuple(history_archive_text._parse_segment(seg)) == ()
    assert list(history_archive_text._segment_rows(seg)) == []
    assert len(history_archive_text._segment_memo) == 0
    assert history_archive_text._segment_memo.total_weight() == 0
