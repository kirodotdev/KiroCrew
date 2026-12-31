"""A live log the writer holds for a moment on Windows is retried, never read as empty.

Windows refuses an open of a file another handle holds without sharing it
(``ERROR_SHARING_VIOLATION``). ``verify_integrity`` must retry that open briefly and,
when the hold outlasts the retries, report the log unreadable rather than count a
clean ``(0, 0)``. Every other outcome of opening the live log keeps its verdict.
The refusals are simulated on a Windows-shaped stand-in of the reader's
``platform_compat`` (its shared-read open), so these run on every OS.
"""

from __future__ import annotations

import errno
import os
import types

import pytest
from sel_helpers import _fill, reset_singleton  # noqa: F401 -- fixture requested by name

import kiro_crew.sel_reader as sel_reader
from kiro_crew import platform_compat, sel
from kiro_crew.sel import SecurityEventLog

_EVENTS = 5


def _win_error(cls: type[OSError], code: int, winerror: int) -> OSError:
    exc = cls(code, "simulated")
    exc.winerror = winerror  # type: ignore[attr-defined]
    return exc


def _busy() -> OSError:
    return _win_error(PermissionError, errno.EACCES, 32)


@pytest.fixture(name="sleeps")
def sleeps_fixture(monkeypatch):
    """The SEL family's ``platform_compat`` binding, patched through its ``sel`` facade,
    with a ``time`` whose ``sleep`` records; every other name answers from the real one.

    The stdlib ``time`` module and ``platform_compat`` itself are untouched.
    """
    slept: list[float] = []

    class _Time(types.ModuleType):
        sleep = staticmethod(slept.append)

        def __getattr__(self, name):
            return getattr(platform_compat.time, name)

    class _Compat(types.ModuleType):
        time = _Time("time")

        def __getattr__(self, name):
            return getattr(platform_compat, name)

    monkeypatch.setattr(sel, "platform_compat", _Compat("platform_compat"))
    return slept


@pytest.fixture(name="log")
def log_fixture(tmp_path):
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    _fill(log, _EVENTS)
    return log


def _refuse_live_open(monkeypatch, log: SecurityEventLog, errors: list[OSError]) -> list[int]:
    """On a simulated Windows host, make the next ``len(errors)`` live-log opens raise.

    The reader opens the live log there with ``open_file_for_shared_read``; the
    stand-in's raises each error in order, then opens the file for real. Requires
    the ``sleeps`` fixture, which installs the reader's ``platform_compat`` stand-in.
    """
    calls: list[int] = []
    compat = sel_reader.platform_compat
    assert compat is not platform_compat, "request the sleeps fixture first"

    def fake_shared_read(path):
        if path == log._path:
            calls.append(1)
            if errors:
                raise errors.pop(0)
        return os.open(os.fspath(path), os.O_RDONLY | getattr(os, "O_BINARY", 0))

    monkeypatch.setattr(compat, "IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(compat, "open_file_for_shared_read", fake_shared_read, raising=False)
    return calls


class TestABusyLiveLog:
    def test_a_brief_hold_is_retried_and_counted(self, log, monkeypatch, sleeps):
        _refuse_live_open(monkeypatch, log, [_busy(), _busy()])
        assert log.verify_integrity() == (_EVENTS, _EVENTS)

    def test_a_brief_hold_still_reads_intact_in_detail(self, log, monkeypatch, sleeps):
        _refuse_live_open(monkeypatch, log, [_busy(), _win_error(PermissionError, 13, 33)])
        result = log.verify_integrity(detailed=True)
        assert (result.total, result.valid, result.status) == (_EVENTS, _EVENTS, "intact")

    def test_a_hold_that_outlasts_the_retries_reads_unreadable(self, log, monkeypatch, sleeps):
        _refuse_live_open(monkeypatch, log, [_busy() for _ in range(100)])
        result = log.verify_integrity(detailed=True)
        assert result.status == "unverifiable", result
        assert result.history_verifiable is False
        with pytest.raises(OSError):
            log.verify_integrity()
        assert sum(sleeps) <= 1.0, "the retries must stay bounded"


class TestEveryOtherOpenKeepsItsVerdict:
    def test_a_readable_live_log_verifies_with_the_same_counts(self, log, sleeps):
        assert log.verify_integrity() == (_EVENTS, _EVENTS)
        assert log.verify_integrity(detailed=True).status == "intact"
        assert sleeps == []

    def test_a_missing_live_log_still_reads_empty(self, tmp_path, monkeypatch, sleeps):
        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        missing = _win_error(FileNotFoundError, errno.ENOENT, 2)
        _refuse_live_open(monkeypatch, log, [missing, missing])
        assert log.verify_integrity() == (0, 0)
        assert log.verify_integrity(detailed=True).status in {"empty", "intact"}
        assert sleeps == []

    def test_a_removed_live_log_reads_empty(self, tmp_path, sleeps):
        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        _fill(log, 1)
        log._path.unlink()
        assert log.verify_integrity() == (0, 0)
        assert log.verify_integrity(detailed=True).status == "empty"

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(PermissionError(errno.EACCES, "denied"), id="posix-denied"),
            pytest.param(_win_error(PermissionError, errno.EACCES, 5), id="windows-access-denied"),
        ],
    )
    def test_a_denied_open_keeps_mains_verdict(self, log, monkeypatch, sleeps, error):
        # Not a transient hold, so it is not retried and is answered as main answers it.
        calls = _refuse_live_open(monkeypatch, log, [error, error])
        assert log.verify_integrity() == (0, 0)
        assert len(calls) == 1
        assert sleeps == []

    def test_a_rotated_segment_still_opens_through_the_funnel(self, tmp_path, monkeypatch, sleeps):
        import kiro_crew.sel as sel_mod

        monkeypatch.setattr(sel_mod, "_SEGMENT_MAX_BYTES", 4 * 1024)
        monkeypatch.setattr(sel_mod, "_SEGMENT_KEEP", 3)
        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        _fill(log, 200)
        segments = log._segments_oldest_first()
        assert segments, "precondition: rotation happened"
        expected = log.verify_integrity()
        opened: list[str] = []
        real = sel_reader._open_segment

        def spy(path, *, pin=None):
            opened.append(path.name)
            return real(path, pin=pin)

        monkeypatch.setattr(sel_reader, "_open_segment", spy)
        assert log.verify_integrity() == expected
        assert expected[0] > _EVENTS
        assert [path.name for path in segments] == opened

    def test_recent_keeps_its_answer_for_a_busy_live_log(self, log, monkeypatch, sleeps):
        _refuse_live_open(monkeypatch, log, [_busy() for _ in range(100)])
        assert log.recent(limit=10) == []

    def test_recent_reads_a_live_log_once_it_is_free(self, log, monkeypatch, sleeps):
        free = len(log.recent(limit=10))
        _refuse_live_open(monkeypatch, log, [])
        assert free == _EVENTS
        assert len(log.recent(limit=10)) == _EVENTS
