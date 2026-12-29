"""The record a bounded lock poll writes at its deadline (``try_lock_at_deadline``).

Four loops poll the folding ``try_acquire_lock`` and raise a "held by another
process" error at their deadline. Before they raise, one last raising try tells a
filesystem that cannot lock (WARNING, with the errno's name) from a real holder
(DEBUG), so the log settles which one it was.
"""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path
from typing import Any, Callable

import pytest

from kiro_crew import (
    agent_panel,
    lock_deadline_record,
    platform_compat,
    session_ledger,
    session_ledger_layout,
)
from kiro_crew.cron_service import store as cron_store
from kiro_crew.dashboard_templates import instance

_LOGGER = logging.getLogger("test_lock_deadline_record")


def _refuse(_fd: int, *, exclusive: bool = False) -> bool:
    raise OSError(errno.ENOLCK, "No locks available")


def _busy(_fd: int, *, exclusive: bool = False) -> bool:
    return False


def _lock_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith("lock ")]


def test_a_refusing_filesystem_logs_a_warning_with_the_errno_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(platform_compat, "try_acquire_lock_or_raise", _refuse)
    fd = os.open(str(tmp_path / "x.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        with caplog.at_level(logging.DEBUG, logger=_LOGGER.name):
            taken = lock_deadline_record.try_lock_at_deadline(
                fd, str(tmp_path / "x.lock"), 5.0, _LOGGER
            )
    finally:
        os.close(fd)
    assert taken is False
    (record,) = _lock_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        "lock not taken: file=x.lock waited=5.0s errno=ENOLCK kind=cannot_lock"
    )
    assert str(tmp_path) not in record.getMessage()


def test_a_real_holder_logs_one_debug_line_with_no_errno(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "held.lock"
    holder = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    waiter = os.open(str(path), os.O_RDWR)
    try:
        assert platform_compat.try_acquire_lock(holder, exclusive=True)
        with caplog.at_level(logging.DEBUG, logger=_LOGGER.name):
            taken = lock_deadline_record.try_lock_at_deadline(waiter, "held.lock", 2.5, _LOGGER)
        platform_compat.release_lock(holder)
    finally:
        os.close(waiter)
        os.close(holder)
    assert taken is False
    (record,) = _lock_records(caplog)
    assert record.levelno == logging.DEBUG
    assert record.getMessage() == "lock busy at deadline: file=held.lock waited=2.5s kind=held"


def test_a_lock_free_at_the_deadline_is_taken_and_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fd = os.open(str(tmp_path / "free.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        with caplog.at_level(logging.DEBUG, logger=_LOGGER.name):
            assert lock_deadline_record.try_lock_at_deadline(fd, "free.lock", 1.0, _LOGGER)
        platform_compat.release_lock(fd)
    finally:
        os.close(fd)
    assert _lock_records(caplog) == []


def _panel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    monkeypatch.setattr(agent_panel, "_LOCK_TIMEOUT_SECS", 0.0)
    monkeypatch.setattr(agent_panel, "try_acquire_lock", _busy)
    return lambda: agent_panel._locked(tmp_path / "panel" / "slug.lock")


def _cron(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    monkeypatch.setattr(platform_compat, "try_acquire_lock", _busy)
    return lambda: cron_store.cron_store_lock(tmp_path / "cron", timeout=0.0)


def _instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    monkeypatch.setattr(instance, "_LOCK_TIMEOUT_SECS", 0.0)
    monkeypatch.setattr(instance, "try_acquire_lock", _busy)
    return lambda: instance._locked(tmp_path / "instance")


def _ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    monkeypatch.setattr(session_ledger_layout, "_LOCK_TIMEOUT_SECS", 0.0)
    monkeypatch.setattr(session_ledger, "try_acquire_lock", _busy)
    return lambda: session_ledger_layout._locked(tmp_path / "ledger")


_LOOPS = [
    pytest.param(
        _panel,
        "kiro_crew.agent_panel",
        OSError,
        "panel lock is held by another process; try again",
        "slug.lock",
        id="agent_panel",
    ),
    pytest.param(
        _cron,
        "kiro_crew.cron",
        cron_store.CronStoreBusy,
        "Could not acquire cron store lock within 0s",
        ".crons.lock",
        id="cron_store",
    ),
    pytest.param(
        _instance,
        "kiro_crew.dashboard_templates.instance",
        instance.InstanceError,
        "this dashboard instance is being written by another writer; try again",
        ".lock",
        id="dashboard_instance",
    ),
    pytest.param(
        _ledger,
        "kiro_crew.session_ledger",
        OSError,
        "ledger lock is held by another process; try again",
        ".lock",
        id="session_ledger",
    ),
]


@pytest.mark.parametrize(("arm", "logger_name", "error", "message", "name"), _LOOPS)
def test_each_loop_logs_a_refusal_and_raises_its_old_message(
    arm: Callable[[Path, pytest.MonkeyPatch], Callable[[], Any]],
    logger_name: str,
    error: type[Exception],
    message: str,
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lock = arm(tmp_path, monkeypatch)
    monkeypatch.setattr(platform_compat, "try_acquire_lock_or_raise", _refuse)
    with caplog.at_level(logging.DEBUG, logger=logger_name):
        with pytest.raises(error) as raised:
            with lock():
                pass
    assert str(raised.value) == message
    (record,) = _lock_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.name == logger_name
    assert f"file={name} " in record.getMessage()
    assert "errno=ENOLCK kind=cannot_lock" in record.getMessage()
    assert str(tmp_path) not in record.getMessage()


@pytest.mark.parametrize(("arm", "logger_name", "error", "message", "name"), _LOOPS)
def test_each_loop_logs_a_holder_at_debug_and_raises_its_old_message(
    arm: Callable[[Path, pytest.MonkeyPatch], Callable[[], Any]],
    logger_name: str,
    error: type[Exception],
    message: str,
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lock = arm(tmp_path, monkeypatch)
    monkeypatch.setattr(platform_compat, "try_acquire_lock_or_raise", _busy)
    with caplog.at_level(logging.DEBUG, logger=logger_name):
        with pytest.raises(error) as raised:
            with lock():
                pass
    assert str(raised.value) == message
    (record,) = _lock_records(caplog)
    assert record.levelno == logging.DEBUG
    assert record.getMessage().endswith("kind=held")
    assert "errno" not in record.getMessage()


@pytest.mark.parametrize(("arm", "logger_name", "error", "message", "name"), _LOOPS)
def test_each_loop_keeps_a_lock_free_at_the_deadline_and_logs_nothing(
    arm: Callable[[Path, pytest.MonkeyPatch], Callable[[], Any]],
    logger_name: str,
    error: type[Exception],
    message: str,
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lock = arm(tmp_path, monkeypatch)
    entered = []
    with caplog.at_level(logging.DEBUG, logger=logger_name):
        with lock():
            entered.append(True)
    assert entered == [True]
    assert _lock_records(caplog) == []
