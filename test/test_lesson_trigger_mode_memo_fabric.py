"""The lesson trigger mode, asked on the event loop for every tool call that needs approval.

With Runtime Fabric on it is read through ``config.load_memo``, so a repeat read with the
config unchanged rebuilds nothing and an edit still reaches the next read. Switched off,
every read builds the config anew.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import lesson_triggers_runtime
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    _invalidate_config_cache()
    load_memo.forget()
    yield home
    load_memo.forget()
    _invalidate_config_cache()


def _set_mode(home: Path, mode: str) -> None:
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps({"memory": {"lesson_triggers": mode}}))
    replace_with_retry(staged, home / "config.json")


def _count_rebuilds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each config this module builds, with the real ``load`` left bound: the memo
    answers only for the real loader."""
    rebuilt: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_filename == lesson_triggers_runtime.__file__:
                rebuilt.append(frame.f_code.co_name)
                break
            frame = frame.f_back
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return rebuilt


def _warmed(read: Callable[[], Any]) -> Any:
    """What *read* answers once the first load of a new data home has settled its files."""
    read()
    return read()


def test_a_repeat_read_builds_no_config(data_home, fabric, monkeypatch):
    _set_mode(data_home, "shadow")
    assert _warmed(lesson_triggers_runtime.configured_mode) == "shadow"
    rebuilt = _count_rebuilds(monkeypatch)
    assert [lesson_triggers_runtime.configured_mode() for _ in range(3)] == ["shadow"] * 3
    assert len(rebuilt) == (0 if fabric else 3)


def test_the_approval_floor_and_the_mode_share_one_build(data_home, runtime_fabric_on, monkeypatch):
    _set_mode(data_home, "enforce")
    floor = _warmed(
        lambda: load_memo.memoized("context.config", KiroCrewConfig.load, lambda config: config)
    )
    rebuilt = _count_rebuilds(monkeypatch)
    assert lesson_triggers_runtime.configured_mode() == floor.memory.lesson_triggers == "enforce"
    assert rebuilt == []


def test_an_edit_reaches_the_next_read(data_home, fabric):
    for mode in ("off", "enforce", "shadow", "off"):
        _set_mode(data_home, mode)
        assert [lesson_triggers_runtime.configured_mode() for _ in range(2)] == [mode] * 2


def test_a_replaced_loader_is_asked_on_every_read(fabric, monkeypatch):
    values = iter(("enforce", "off", "shadow"))
    monkeypatch.setattr(
        KiroCrewConfig,
        "load",
        lambda: SimpleNamespace(memory=SimpleNamespace(lesson_triggers=next(values))),
    )
    read = [lesson_triggers_runtime.configured_mode() for _ in range(3)]
    assert read == ["enforce", "off", "shadow"]


def test_a_config_that_cannot_be_read_is_off_and_logged_each_time(fabric, monkeypatch, caplog):
    def broken():
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", broken)
    with caplog.at_level(logging.DEBUG, logger=lesson_triggers_runtime.logger.name):
        read = [lesson_triggers_runtime.configured_mode() for _ in range(3)]
    assert read == [lesson_triggers_runtime.MODE_OFF] * 3
    logged = [r for r in caplog.records if r.name == lesson_triggers_runtime.logger.name]
    assert len(logged) == 3
