"""Memory consolidation reads the rows a size rotation archived before it had read them.

``last_consolidated`` counts from the first live row. A rotation moves it down by the
rows that leave; below 0 it counts unread rows in the ``rotate`` segments, which a
snapshot reads before the live ones.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from test_consolidation_bounded_window import _make_consolidator

from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_text import rotated_segment_paths

_KEY = "chat"


def _row(i: int) -> dict:
    ts = f"2026-12-20T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00"
    return {"role": "user", "content": f"row {i}", "ts": ts, "meta": {"mid": f"m{i}"}}


@pytest.fixture
def log(tmp_path, monkeypatch) -> ConversationLog:
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 1000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 1)
    return ConversationLog(base_dir=tmp_path / "sessions")


def _chat(log: ConversationLog, rows: int, marker: int) -> None:
    head = {"_type": "metadata", "created_at": _row(0)["ts"], "last_consolidated": marker}
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [head, *(_row(i) for i in range(rows))]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _rotate(log: ConversationLog, drop: int) -> None:
    assert log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=drop) == drop


def _unread(log: ConversationLog) -> list[str]:
    return [row["content"] for row in log.snapshot_for_consolidation(_KEY)[0]]


def _want(first: int, last: int) -> list[str]:
    return [f"row {i}" for i in range(first, last)]


def test_unread_rows_are_read_from_every_segment_in_order(log):
    _chat(log, 60, marker=10)
    _rotate(log, 30)
    _rotate(log, 20)

    assert log._read_metadata(_KEY)["last_consolidated"] == -40
    assert log.consolidation_counts(_KEY) == (10, 50)
    assert _unread(log) == _want(10, 60)


def test_marking_moves_through_the_archive_into_the_live_file(log):
    _chat(log, 60, marker=10)
    _rotate(log, 30)
    generation = log.rotation_generation(_KEY)

    log.mark_consolidated(_KEY, -5, generation)
    assert _unread(log) == _want(25, 60)

    log.mark_consolidated(_KEY, 4, generation)
    assert _unread(log) == _want(34, 60)


def test_a_bounded_read_stops_inside_the_archive_and_can_be_read_again(log):
    _chat(log, 900, marker=0)
    _rotate(log, 800)

    rows, total, _generation, _sub = log.snapshot_for_consolidation(
        _KEY, plan=lambda offset, total, generation: (offset, lambda got: len(got) >= 300)
    )
    assert (rows.start, rows.offset, total) == (-800, -800, 100)
    assert [r["content"] for r in rows] == _want(0, 320)

    again = log.snapshot_for_consolidation(_KEY, recheck=(rows.start, len(rows), total))[0]
    assert list(again) == list(rows)
    assert again.appended == []


def test_a_reset_after_a_rotation_keeps_the_archived_backlog(log):
    _chat(log, 60, marker=10)
    stale = log.rotation_generation(_KEY)
    _rotate(log, 30)

    log.mark_consolidated(_KEY, 40, stale)

    assert _unread(log) == _want(10, 60)


def test_rows_gone_from_the_archive_lower_the_marker(log):
    _chat(log, 60, marker=0)
    _rotate(log, 30)
    _rotate(log, 20)
    rotated_segment_paths(log._dir, log._path(_KEY).stem)[0].unlink()

    assert _unread(log) == _want(30, 60)
    assert log._read_metadata(_KEY)["last_consolidated"] == -20


@pytest.mark.asyncio
async def test_a_consolidation_pass_prompts_the_archived_rows_and_advances(log, tmp_path):
    _chat(log, 60, marker=10)
    _rotate(log, 30)
    consolidator = _make_consolidator(log)
    model = AsyncMock(return_value={"history_entry": "e"})

    with patch.object(consolidator, "_call_llm", model):
        await consolidator._consolidate(_KEY, include_history=True)

    prompt = model.await_args.args[0]
    assert "row 10" in prompt and "row 59" in prompt and "row 9\n" not in prompt
    assert log._read_metadata(_KEY)["last_consolidated"] == 30
    assert log.unconsolidated_count(_KEY) == 0


def test_a_segment_of_a_rotation_that_never_rewrote_the_file_is_not_counted(log, monkeypatch):
    _chat(log, 60, marker=0)
    _rotate(log, 30)

    def killed(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr("kiro_crew.history_rewrite.rewrite_transcript", killed)
        m.setattr("kiro_crew.history_rewrite._drop_unlanded_archive", lambda *_a: None)
        with pytest.raises(KeyboardInterrupt):
            _rotate(log, 20)

    assert len(rotated_segment_paths(log._dir, log._path(_KEY).stem)) == 2
    assert _unread(log) == _want(0, 60)


def test_an_appends_rotation_keeps_the_unread_rows(log):
    _chat(log, 60, marker=0)
    log.append(_KEY, "user", "row 60")

    assert log.rotation_generation(_KEY) == 1
    assert _unread(log) == _want(0, 61)


def test_a_live_row_equal_to_a_segments_first_does_not_hide_it(log):
    rows = [_row(0), _row(1), _row(0), *(_row(i) for i in range(3, 40))]
    head = {"_type": "metadata", "created_at": _row(0)["ts"], "last_consolidated": 0}
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in [head, *rows]), "utf-8")
    _rotate(log, 2)

    assert _unread(log) == ["row 0", "row 1", "row 0", *_want(3, 40)]


def test_a_segment_with_a_damaged_header_leaves_the_marker(log):
    _chat(log, 60, marker=0)
    _rotate(log, 30)
    segment = rotated_segment_paths(log._dir, log._path(_KEY).stem)[0]
    whole = segment.read_bytes()
    segment.write_bytes(b"torn" + whole)

    with pytest.raises(OSError):
        log.snapshot_for_consolidation(_KEY)

    assert log._read_metadata(_KEY)["last_consolidated"] == -30
    segment.write_bytes(whole)
    assert _unread(log) == _want(0, 60)


@pytest.mark.parametrize("read", [0, 4])
def test_a_damaged_line_that_rotates_does_not_make_a_row_be_read_twice(log, read):
    _chat(log, 60, marker=read)
    path = log._path(_KEY)
    lines = path.read_text("utf-8").splitlines(keepends=True)
    path.write_text("".join([*lines[:3], '{"torn\n', *lines[3:]]), "utf-8")
    _rotate(log, 31)

    assert log._read_metadata(_KEY)["last_consolidated"] == read - 30
    assert _unread(log) == _want(read, 60)


@pytest.mark.parametrize("keep", [0, 20, -1])
def test_a_truncated_segment_leaves_the_marker(log, keep):
    _chat(log, 60, marker=0)
    _rotate(log, 30)
    segment = rotated_segment_paths(log._dir, log._path(_KEY).stem)[0]
    whole = segment.read_bytes()
    # -1 cuts inside the last row, which leaves the line count whole.
    cut = whole[:-5] if keep < 0 else b"".join(whole.splitlines(keepends=True)[:keep])
    segment.write_bytes(cut)

    with pytest.raises(OSError):
        log.snapshot_for_consolidation(_KEY)

    assert log._read_metadata(_KEY)["last_consolidated"] == -30
    segment.write_bytes(whole)
    assert _unread(log) == _want(0, 60)


def test_later_passes_start_at_the_first_unread_row(log):
    _chat(log, 900, marker=0)
    _rotate(log, 800)
    assert _unread(log)[:1] == ["row 0"]
    log.mark_consolidated(_KEY, -200, log.rotation_generation(_KEY))

    assert _unread(log) == _want(600, 900)


def test_a_rotation_passes_over_a_killed_rotations_segment(log, monkeypatch):
    # No ids: nothing tells the next rotation that the killed one archived these rows.
    head = {"_type": "metadata", "created_at": _row(0)["ts"], "last_consolidated": 0}
    rows = [{k: v for k, v in _row(i).items() if k != "meta"} for i in range(60)]
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in [head, *rows]), "utf-8")
    _rotate(log, 30)

    def killed(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr("kiro_crew.history_rewrite.rewrite_transcript", killed)
        m.setattr("kiro_crew.history_rewrite._drop_unlanded_archive", lambda *_a: None)
        with pytest.raises(KeyboardInterrupt):
            _rotate(log, 20)
    _rotate(log, 20)

    assert _unread(log) == _want(0, 60)


def test_an_identical_row_left_live_does_not_hide_the_archived_one(log):
    twin = {"role": "user", "content": "twin", "ts": _row(0)["ts"]}
    head = {"_type": "metadata", "created_at": _row(0)["ts"], "last_consolidated": 0}
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [head, twin, twin, *(_row(i) for i in range(2, 30))]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")
    _rotate(log, 1)

    assert _unread(log) == ["twin", "twin", *_want(2, 30)]


def test_a_blank_line_that_rotates_is_not_counted_as_a_row(log):
    _chat(log, 60, marker=2)
    path = log._path(_KEY)
    lines = path.read_text("utf-8").splitlines(keepends=True)
    path.write_text("".join([*lines[:3], "\n", *lines[3:]]), "utf-8")
    _rotate(log, 3)

    assert log._read_metadata(_KEY)["last_consolidated"] == 0
    assert _unread(log) == _want(2, 60)


@pytest.mark.asyncio
async def test_an_unreadable_archive_backs_off_without_charging(log):
    _chat(log, 60, marker=0)
    _rotate(log, 30)
    segment = rotated_segment_paths(log._dir, log._path(_KEY).stem)[0]
    segment.write_bytes(b"torn" + segment.read_bytes())
    consolidator = _make_consolidator(log)
    model = AsyncMock()

    with patch.object(consolidator, "_call_llm", model):
        with pytest.raises(OSError):
            await consolidator._consolidate(_KEY, include_history=True)

    meta = log._read_metadata(_KEY)
    assert meta["consolidation_env_failures"] == 1
    assert meta["consolidation_retry_at"] > 0
    assert "consolidation_attempts" not in meta
    assert meta["last_consolidated"] == -30
    model.assert_not_awaited()


def test_rows_a_tab_writes_back_never_displace_unread_ones(log):
    _chat(log, 900, marker=0)
    _rotate(log, 600)
    _rotate(log, 50)
    path = log._path(_KEY)
    head = path.read_text("utf-8").splitlines(keepends=True)[0]
    window = "".join(json.dumps(_row(i)) + "\n" for i in range(300, 900))
    path.write_text(head + window, "utf-8")

    # 300-649 are read twice; every row is read.
    assert _unread(log) == [*_want(0, 650), *_want(300, 900)]


def test_a_later_shorter_rotation_does_not_skip_rows_a_killed_one_archived(log, monkeypatch):
    _chat(log, 900, marker=0)

    def killed(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr("kiro_crew.history_rewrite.rewrite_transcript", killed)
        m.setattr("kiro_crew.history_rewrite._drop_unlanded_archive", lambda *_a: None)
        with pytest.raises(KeyboardInterrupt):
            _rotate(log, 600)
    _rotate(log, 300)

    # The killed rotation's segment is reused; rows 300-599 are still live and read twice.
    assert log._read_metadata(_KEY)["last_consolidated"] == -600
    assert _unread(log) == [*_want(0, 600), *_want(300, 900)]
    _rotate(log, 300)
    assert _unread(log) == _want(0, 900)


def test_a_control_record_in_a_segment_is_not_read_as_missing_rows(log):
    _chat(log, 60, marker=0)
    path = log._path(_KEY)
    lines = path.read_text("utf-8").splitlines(keepends=True)
    path.write_text("".join([*lines[:3], '{"_type": "metadata"}\n', *lines[3:]]), "utf-8")
    _rotate(log, 31)

    assert _unread(log) == _want(0, 60)


def test_a_torn_control_line_in_a_segment_does_not_stop_the_read(log):
    _chat(log, 60, marker=0)
    path = log._path(_KEY)
    lines = path.read_text("utf-8").splitlines(keepends=True)
    path.write_text("".join([*lines[:3], '{"_type": torn\n', *lines[3:]]), "utf-8")
    _rotate(log, 31)

    assert _unread(log) == _want(0, 60)


def test_an_archive_that_cannot_be_listed_keeps_the_file_whole(log, monkeypatch):
    _chat(log, 60, marker=0)
    before = log._path(_KEY).read_bytes()

    def unlistable(*_args):
        raise OSError("no listing")

    monkeypatch.setattr("kiro_crew.history_archive_text.rotated_segment_paths", unlistable)

    assert log._maybe_rotate(log._path(_KEY), _KEY, drop_at_most=30) == 0
    assert log._path(_KEY).read_bytes() == before


def test_a_partly_reused_segment_of_a_killed_rotation_loses_no_row(log, monkeypatch):
    _chat(log, 400, marker=0)

    def killed(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr("kiro_crew.history_rewrite.rewrite_transcript", killed)
        m.setattr("kiro_crew.history_rewrite._drop_unlanded_archive", lambda *_a: None)
        with pytest.raises(KeyboardInterrupt):
            _rotate(log, 300)
    path = log._path(_KEY)
    lines = path.read_text("utf-8").splitlines(keepends=True)
    merged = [*lines[:101], json.dumps(_row(9000)) + "\n", *lines[101:]]
    path.write_text("".join(merged), "utf-8")
    _rotate(log, 301)

    assert {*_want(0, 400), "row 9000"} <= set(_unread(log))


def test_a_line_too_deep_to_parse_does_not_stop_a_rotation(log):
    _chat(log, 60, marker=0)
    path = log._path(_KEY)
    lines = path.read_text("utf-8").splitlines(keepends=True)
    deep = '{"role": "user", "content": ' + "[" * 100_000 + "]" * 100_000 + "}\n"
    path.write_text("".join([*lines[:3], deep, *lines[3:]]), "utf-8")
    _rotate(log, 31)

    assert _unread(log) == _want(0, 60)


@pytest.mark.asyncio
async def test_a_preference_pass_waits_after_an_unreadable_archive(log):
    _chat(log, 300, marker=0)
    _rotate(log, 100)
    segment = rotated_segment_paths(log._dir, log._path(_KEY).stem)[0]
    segment.write_bytes(b"torn" + segment.read_bytes())
    consolidator = _make_consolidator(log)

    with patch.object(consolidator, "_call_llm", AsyncMock()) as model:
        await consolidator._threshold_pass(_KEY, consolidator._claim_count(_KEY))

    model.assert_not_awaited()
    assert consolidator._prefs_retry[_KEY][1] > 0
