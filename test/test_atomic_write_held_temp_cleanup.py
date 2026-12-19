"""A failed Windows publish keeps removing its staged temp file while a handle holds it.

A handle opened without ``FILE_SHARE_DELETE`` refuses both the rename and the
cleanup unlink, so one cleanup try left a full copy of the new payload beside
the target. ``windows_sim`` raises the same ``PermissionError`` on any
OS; these pin that the cleanup is retried, gated to Windows, run on a daemon
thread (here run inline, so nothing waits), and logged when the hold outlasts it.
"""

from __future__ import annotations

import logging
import os
import types

import pytest
from windows_sim import replace_sharing_violation

from kiro_crew import atomic_write as aw
from kiro_crew import atomic_write_held_temp as held
from kiro_crew import platform_compat
from kiro_crew import platform_compat_files as files_mod


@pytest.fixture(autouse=True)
def _no_backoff_sleep(_floor_monkeypatch):
    _floor_monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    _floor_monkeypatch.setattr(files_mod, "_RMTREE_BACKOFF_SECONDS", 0)


def _held_tmp_unlink(monkeypatch, times: int, root) -> dict:
    """Refuse the first *times* unlinks of a ``.tmp`` under *root* as Windows does (winerror 32).

    Only paths under the test's own *root* are counted or refused, so an
    ``atomic_write`` from another thread in the worker passes straight through.
    The tests scope ``replace_sharing_violation`` to their own target path too.
    """
    real_unlink = os.unlink
    prefix = os.path.join(os.path.abspath(root), "")
    state = {"n": 0}

    def unlink(path, *args, **kwargs):
        name = os.fspath(path)
        if name.endswith(".tmp") and os.path.abspath(name).startswith(prefix):
            state["n"] += 1
            if state["n"] <= times:
                exc = PermissionError(13, "[WinError 32] in use by another process", path)
                exc.winerror = 32
                raise exc
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    return state


@pytest.fixture
def started(monkeypatch) -> list[tuple[str, bool]]:
    """Run each cleanup thread inline when it starts, and record its name and daemon flag."""
    started: list[tuple[str, bool]] = []

    class _InlineThread:
        def __init__(self, *, target, args, name, daemon):
            self._run = lambda: target(*args)
            started.append((name, daemon))

        def start(self):
            self._run()

    monkeypatch.setattr(held, "threading", types.SimpleNamespace(Thread=_InlineThread))
    return started


def _tmp_leftovers(directory):
    return sorted(p.name for p in directory.glob("*.tmp"))


def test_a_held_temp_is_removed_once_the_holder_lets_go(tmp_path, monkeypatch, started):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    target = tmp_path / "state.json"

    sim = _held_tmp_unlink(monkeypatch, times=3, root=tmp_path)
    with replace_sharing_violation(match=str(target), times=10_000):
        with pytest.raises(PermissionError):
            aw.atomic_write(target, "payload-v1")

    # The first unlink and two retries are refused, the third retry removes it, and
    # the by-name path's own second cleanup call finds it gone.
    assert sim["n"] == 5
    assert _tmp_leftovers(tmp_path) == []
    assert started and all(name == "atomic-write-temp-cleanup" and d for name, d in started)


def test_a_temp_held_past_the_window_is_logged(tmp_path, monkeypatch, caplog, started):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    target = tmp_path / "state.json"

    with caplog.at_level(logging.WARNING, logger="kiro_crew.atomic_write"):
        _held_tmp_unlink(monkeypatch, times=10_000, root=tmp_path)
        with replace_sharing_violation(match=str(target), times=10_000):
            with pytest.raises(PermissionError):
                aw.atomic_write(target, "payload-v1")

    leftovers = _tmp_leftovers(tmp_path)
    assert len(leftovers) == 1
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and leftovers[0] in r.getMessage()
    ]
    # One line before the background retry, so an exit inside its window is not silent.
    assert any("removing it in the background" in m for m in warnings)
    gave_up = [m for m in warnings if "left in place" in m]
    assert gave_up and all("held open by another process" in m for m in gave_up)
    assert started and all(name == "atomic-write-temp-cleanup" and d for name, d in started)


def test_posix_does_not_retry_the_cleanup(tmp_path, monkeypatch, started):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    target = tmp_path / "state.json"

    sim = _held_tmp_unlink(monkeypatch, times=1, root=tmp_path)
    with replace_sharing_violation(match=str(target), times=1):
        with pytest.raises(PermissionError):
            aw.atomic_write(target, "payload-v1")

    # One refused unlink, then the caller's own second cleanup call removes it.
    assert sim["n"] == 2
    assert _tmp_leftovers(tmp_path) == []
    assert started == []


def test_a_cleanup_already_running_for_a_temp_starts_no_second_one(monkeypatch, started):
    monkeypatch.setattr(held, "_HELD_TEMP_CLEANUPS", {"held.tmp"})
    held._unlink_held_temp("held.tmp")
    assert started == []


def test_a_cleanup_thread_that_cannot_start_is_logged(monkeypatch, caplog):
    class _NoThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(held, "threading", types.SimpleNamespace(Thread=_NoThread))
    with caplog.at_level(logging.WARNING, logger="kiro_crew.atomic_write"):
        held._unlink_held_temp("held.tmp")
    assert any("left in place" in r.getMessage() for r in caplog.records)
    assert "held.tmp" not in held._HELD_TEMP_CLEANUPS


class _Joined:
    def __init__(self, joined: list[float]):
        self._joined = joined

    def join(self, timeout: float) -> None:
        self._joined.append(timeout)


def test_a_normal_exit_waits_for_each_running_cleanup(monkeypatch):
    """Daemon retries stop at interpreter exit, so the exit drain joins each one."""
    joined: list[float] = []
    running = {"a.tmp": _Joined(joined), "b.tmp": _Joined(joined)}
    monkeypatch.setattr(held, "_HELD_TEMP_THREADS", running)
    monkeypatch.setattr(held, "time", types.SimpleNamespace(monotonic=lambda: 100.0))
    held._drain_held_temp_cleanups()
    assert joined == [held._DRAIN_SECONDS, held._DRAIN_SECONDS]


def test_the_exit_drain_stops_once_its_budget_is_spent(monkeypatch):
    joined: list[float] = []
    clock = iter([0.0, 1.0, held._DRAIN_SECONDS + 1])
    running = {"a.tmp": _Joined(joined), "b.tmp": _Joined(joined)}
    monkeypatch.setattr(held, "_HELD_TEMP_THREADS", running)
    monkeypatch.setattr(held, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))
    held._drain_held_temp_cleanups()
    assert joined == [held._DRAIN_SECONDS - 1]


def test_a_finished_cleanup_is_no_longer_waited_for(tmp_path, monkeypatch, started):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _held_tmp_unlink(monkeypatch, times=1, root=tmp_path)
    tmp = tmp_path / "x.tmp"
    tmp.write_text("payload")
    held._unlink_held_temp(str(tmp))
    assert started and not tmp.exists()
    assert str(tmp) not in held._HELD_TEMP_THREADS
