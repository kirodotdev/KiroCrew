"""Whether an app backend of an earlier gateway may still run, asked before it is ended."""

from __future__ import annotations

import json
import os

import pytest

from kiro_crew import platform_compat
from kiro_crew.apps.backend_runtime import pidfile
from kiro_crew.dashboard import leftover_app_backends as leftover


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def _record(home, row) -> None:
    (home / leftover.PIDFILE).write_text(json.dumps({"some-app": row}), encoding="utf-8")


def _processes(monkeypatch, *, liveness=platform_compat.PID_ALIVE, started="t1", group=False):
    monkeypatch.setattr(platform_compat, "pid_liveness", lambda _pid: liveness)
    monkeypatch.setattr(platform_compat, "process_start_time", lambda _pid: started)
    monkeypatch.setattr(platform_compat, "pgroup_exists", lambda _pid: group, raising=False)


def test_it_reads_the_record_the_backends_leave(home):
    assert pidfile._pidfile_path() == home / leftover.PIDFILE
    assert leftover.may_run(home) is False
    pidfile._record_app_pid("some-app", os.getpid(), 9100, "instance")
    assert leftover.may_run(home) is True
    pidfile._forget_app_pid("some-app")
    assert leftover.may_run(home) is False


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '"x"'])
def test_a_record_that_cannot_be_read_may_name_one(home, text):
    (home / leftover.PIDFILE).write_text(text, encoding="utf-8")
    assert leftover.may_run(home) is True


@pytest.mark.parametrize(
    ("recorded", "running", "may"),
    [("t1", "t1", True), ("t1", "t2", False), ("t1", None, True), (None, "t2", True)],
    ids=["the same process", "the number used again", "start unknown", "start not recorded"],
)
def test_a_live_process_counts_unless_it_is_known_to_be_another(
    home, monkeypatch, recorded, running, may
):
    _processes(monkeypatch, started=running)
    _record(home, {"pid": 4242, "start_time": recorded, "port": 9100})
    assert leftover.may_run(home) is may


def test_a_process_that_may_not_be_asked_counts(home, monkeypatch):
    _processes(monkeypatch, liveness=platform_compat.PID_UNSIGNALABLE, started=None)
    _record(home, {"pid": 4242, "start_time": "t1", "port": 9100})
    assert leftover.may_run(home) is True


@pytest.mark.parametrize(
    ("windows", "group", "may"), [(False, True, True), (False, False, False), (True, True, False)]
)
def test_what_a_dead_backend_started_counts_while_its_group_lives(
    home, monkeypatch, windows, group, may
):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    _processes(monkeypatch, liveness=platform_compat.PID_DEAD, group=group)
    _record(home, {"pid": 4242, "start_time": "t1", "port": 9100})
    assert leftover.may_run(home) is may


@pytest.mark.parametrize("row", [7, {}, {"pid": "x"}, {"pid": None}, {"pid": 0}, {"pid": -5}])
def test_a_row_that_names_no_process_is_none(home, monkeypatch, row):
    _processes(monkeypatch)
    _record(home, row)
    assert leftover.may_run(home) is False
