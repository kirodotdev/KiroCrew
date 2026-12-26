"""An appended bell note reads the notifications file back only when the trim is due.

``_persist_notification`` counts the rows it appends to a file it last saw, and reads
the file again whenever it is not as this process left it.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.atomic_write import atomic_write
from kiro_crew.dashboard import state as state_facade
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
    # Through the facade, which carries the patch to every owner that holds the name.
    return patch.object(
        state_facade,
        "_read_notification_lines",
        wraps=notification_log._read_notification_lines,
    )


class _HookedAppend:
    """The append handle ``_persist_notification`` opens, with hooks around its write.

    ``before_write`` runs after ``fstat`` has read the size and before the row lands;
    ``after_close`` runs between the close and the ``stat`` that follows it.
    """

    def __init__(self, handle, before_write=None, after_close=None):
        self._handle = handle
        self._before_write = before_write
        self._after_close = after_close

    def fileno(self):
        return self._handle.fileno()

    def write(self, text):
        if self._before_write is not None:
            self._before_write()
        return self._handle.write(text)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._handle.close()
        if self._after_close is not None:
            self._after_close()
        return False


def _hooked_appends(**hooks):
    """Patch the ``open`` ``notification_log`` resolves so its append handle is hooked.

    ``open`` is a builtin no module of the family binds, so the patch reaches only this
    owner; every read keeps the real ``open``.
    """

    def hooked_open(file, mode="r", *args, **kwargs):
        handle = open(file, mode, *args, **kwargs)
        return _HookedAppend(handle, **hooks) if "a" in mode else handle

    return patch.object(notification_log, "open", hooked_open, create=True)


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


def test_a_row_another_writer_appends_mid_append_is_read_again(path):
    for i in range(10):
        notification_log._persist_notification(_note(i))
    interleaved = []

    def another_writer():
        interleaved.append(True)
        _append(path, _note(-1))

    with _hooked_appends(before_write=another_writer):
        with _counting_reads() as reads:
            notification_log._persist_notification(_note(10))
    assert interleaved
    assert reads.call_count == 1
    _assert_count_matches_the_file(path)


@pytest.mark.parametrize("left", [b"", b'{"title":"cut', b'{"title":"whole"}\n'])
def test_a_file_shortened_while_its_tail_is_checked_still_takes_the_row(path, left):
    notification_log._persist_notification(_note(0))
    shortened = []

    def shorten_after_the_first_seek(fd, *args):
        position = os.lseek(fd, *args)
        if not shortened and os.path.samestat(os.fstat(fd), path.stat()):
            shortened.append(True)
            path.write_bytes(left)
        return position

    # The family's own ``os`` name, through the facade: the shared module is untouched.
    hooked_os = SimpleNamespace(**{**vars(os), "lseek": shorten_after_the_first_seek})
    with patch.object(state_facade, "os", hooked_os):
        assert notification_log._persist_notification(_note(1))
    assert shortened
    row = json.dumps(_note(1)).encode()
    assert path.read_bytes().splitlines() == left.splitlines() + [row]
    _assert_count_matches_the_file(path)


def test_a_same_size_replacement_after_the_append_is_read_again(path):
    for i in range(10):
        notification_log._persist_notification(_note(i))
    replaced = []

    def replace_with_the_same_size():
        replaced.append(True)
        size = path.stat().st_size
        row = json.dumps(_note(-1))
        atomic_write(path, row + " " * (size - len(row) - 1) + "\n", mode=0o600, newline="")

    with _hooked_appends(after_close=replace_with_the_same_size):
        with _counting_reads() as reads:
            notification_log._persist_notification(_note(10))
    assert replaced
    assert reads.call_count == 1
    _assert_count_matches_the_file(path)


def test_a_failed_stat_after_the_write_still_reports_the_row_written(path):
    notification_log._persist_notification(_note(0))
    moved = path.with_name("moved.jsonl")
    with _hooked_appends(after_close=lambda: path.replace(moved)):
        assert notification_log._persist_notification(_note(1))
    assert notification_log._seen_file is None
    assert len(notification_log._read_notification_lines(moved)) == 2
