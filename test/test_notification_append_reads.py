"""An appended bell note reads the notifications file back only when the trim is due.

``_persist_notification`` counts the rows it appends to a file it last saw, and reads
the file again whenever it is not as this process left it.
"""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest

from kiro_crew.atomic_write import atomic_write
from kiro_crew.dashboard.state_parts import notification_log

_LIMIT = notification_log._MAX_PERSISTED_NOTIFICATIONS * 2


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    resolved = notification_log._notifications_path()
    assert resolved.parent == tmp_path
    return resolved


def _note(i: int) -> dict:
    return {
        "kind": "agent",
        "source": "system",
        "channel": "system.agent",
        "priority": "default",
        "title": f"step {i} finished",
        "body": "b" * 300,
        "ts": f"2026-12-04T00:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
    }


def _counting_reads():
    return patch.object(
        notification_log,
        "_read_notification_lines",
        wraps=notification_log._read_notification_lines,
    )


def test_appends_below_the_threshold_read_the_file_once(path):
    with _counting_reads() as reads:
        for i in range(_LIMIT):
            assert notification_log._persist_notification(_note(i))
    assert reads.call_count == 1, f"{reads.call_count} reads for {_LIMIT} appends"
    assert len(notification_log._read_notification_lines(path)) == _LIMIT


def test_the_trim_runs_on_the_append_that_passes_the_threshold(path):
    for i in range(_LIMIT):
        notification_log._persist_notification(_note(i))
    assert len(notification_log._read_notification_lines(path)) == _LIMIT

    notification_log._persist_notification(_note(_LIMIT))

    lines = notification_log._read_notification_lines(path)
    assert len(lines) == notification_log._MAX_PERSISTED_NOTIFICATIONS
    assert json.loads(lines[-1])["title"] == f"step {_LIMIT} finished"


def test_after_a_trim_the_file_is_read_once_more_then_counted(path):
    for i in range(_LIMIT + 1):
        notification_log._persist_notification(_note(i))
    with _counting_reads() as reads:
        for i in range(_LIMIT + 1, _LIMIT + 11):
            notification_log._persist_notification(_note(i))
    assert reads.call_count == 1
    _assert_count_matches_the_file(path)


def _append(path, note: dict) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(note) + "\n")


def _assert_count_matches_the_file(path) -> None:
    seen = notification_log._seen_file
    assert seen is not None
    assert seen.lines == len(notification_log._read_notification_lines(path))


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda p: atomic_write(p, json.dumps(_note(-1)) + "\n", mode=0o600), id="replaced"
        ),
        pytest.param(lambda p: _append(p, _note(-1)), id="appended"),
        pytest.param(lambda p: p.write_text("", encoding="utf-8"), id="truncated"),
    ],
)
def test_a_file_another_writer_changed_is_read_again(path, change):
    for i in range(10):
        notification_log._persist_notification(_note(i))
    change(path)
    with _counting_reads() as reads:
        notification_log._persist_notification(_note(10))
    assert reads.call_count == 1
    _assert_count_matches_the_file(path)


class _OsWithAnotherWriter:
    """``os`` for ``notification_log`` alone, whose ``fstat`` lets another writer append.

    The shared ``os`` module stays untouched, so no other thread's ``fstat`` can
    trigger the write outside the window the test means.
    """

    def __init__(self, path):
        self.path = path
        self.interleaved = False

    def __getattr__(self, name):
        return getattr(os, name)

    def fstat(self, fd):
        result = os.fstat(fd)
        if not self.interleaved:
            self.interleaved = True
            _append(self.path, _note(-1))
        return result


def test_a_row_another_writer_appends_mid_append_is_read_again(path):
    for i in range(10):
        notification_log._persist_notification(_note(i))
    proxy = _OsWithAnotherWriter(path)
    with patch.object(notification_log, "os", proxy):
        with _counting_reads() as reads:
            notification_log._persist_notification(_note(10))
    assert proxy.interleaved
    assert reads.call_count == 1
    _assert_count_matches_the_file(path)


class _OsWithASameSizeReplacement:
    """``os`` for ``notification_log`` alone, whose first ``stat`` sees a replaced file.

    The replacement is exactly as long as the appended file and holds fewer lines, so
    only the inode tells it apart from this process's own append.
    """

    def __init__(self, path):
        self.path = path
        self.replaced = False

    def __getattr__(self, name):
        return getattr(os, name)

    def stat(self, target, *args, **kwargs):
        if not self.replaced and target == self.path:
            self.replaced = True
            size = os.stat(self.path).st_size
            row = json.dumps(_note(-1))
            atomic_write(self.path, row + " " * (size - len(row) - 1) + "\n", mode=0o600)
        return os.stat(target, *args, **kwargs)


def test_a_same_size_replacement_after_the_append_is_read_again(path):
    for i in range(10):
        notification_log._persist_notification(_note(i))
    proxy = _OsWithASameSizeReplacement(path)
    with patch.object(notification_log, "os", proxy):
        with _counting_reads() as reads:
            notification_log._persist_notification(_note(10))
    assert proxy.replaced
    assert reads.call_count == 1
    _assert_count_matches_the_file(path)


def test_a_failed_stat_after_the_write_still_reports_the_row_written(path):
    notification_log._persist_notification(_note(0))

    class _OsWhoseStatFails:
        def __getattr__(self, name):
            return getattr(os, name)

        def stat(self, target, *args, **kwargs):
            raise PermissionError(target)

    with patch.object(notification_log, "os", _OsWhoseStatFails()):
        assert notification_log._persist_notification(_note(1))
    assert notification_log._seen_file is None
    assert len(notification_log._read_notification_lines(path)) == 2
