"""A follow-up ``build_message`` reads its config fields from the config memo.

Every chat turn builds one message, and each config read in ``context_assembly``
on that path rebuilt the whole settings tree. The reads go through
``load_memo.memoized``, so a repeat build with the config unchanged rebuilds
nothing from this package, and an edit to the config file reaches the next build.
Loads are counted by the file that called ``KiroCrewConfig.load``, so a load made
by another package does not move these counts.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import resource_status
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

_SESSION = "dashboard:config-memo"
_PACKAGE = str(Path("kiro_crew", "context_assembly"))


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    from kiro_crew.config import load_memo

    load_memo.forget()
    yield home
    load_memo.forget()


@pytest.fixture(autouse=True)
def _quiet_host(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the host readings the turn rail quotes when a ceiling is near.

    The builds below are compared for equality, and a busy runner's free memory,
    load or task count differs from one build to the next. The probe and its
    config load stay real. The pins sit on the floor patch stack, so a test's own
    ``monkeypatch.undo()`` does not lift them.
    """
    _floor_monkeypatch.setattr(resource_status, "_read_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_measured_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_load_per_cpu", lambda _cpu_count: 0.1)
    _floor_monkeypatch.setattr(resource_status, "_read_agent_slice_tasks", lambda: (-1, -1, -1))
    _floor_monkeypatch.setattr(resource_status, "_memory_limit_out_of_view", lambda: False)
    _floor_monkeypatch.setattr(resource_status, "read_memory_pressure_level", lambda: None)


def _write_language(home: Path, language: str) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.setdefault("dashboard", {})["preferred_language"] = language
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _package_loads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the calling file of each full config rebuild made from this package,
    leaving the real ``load`` bound (the memo answers only for the real loader)."""
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        caller = frame.f_back.f_code.co_filename if frame and frame.f_back else ""
        if _PACKAGE in caller:
            callers.append(caller)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return callers


def _builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def _follow_up(builder: ContextBuilder) -> str:
    msg, _ = builder.build_message("check the dock", False, session_key=_SESSION)
    return msg


def test_a_repeat_follow_up_rebuilds_no_config_from_the_package(
    data_home, tmp_path, monkeypatch, frozen_prompt_clock
):
    _write_language(data_home, "fr")
    builder = _builder(tmp_path)
    # The first load may write normalized fields back, which is a change to the file;
    # from then on the file is what the memo sees on every build.
    first = _follow_up(builder)
    assert _follow_up(builder) == first
    callers = _package_loads(monkeypatch)
    repeat = _follow_up(builder)
    assert callers == []
    assert repeat == first
    assert "French" in repeat


def test_an_edited_config_reaches_the_next_build(data_home, tmp_path):
    _write_language(data_home, "fr")
    builder = _builder(tmp_path)
    _follow_up(builder)
    assert "French" in _follow_up(builder)
    _write_language(data_home, "es")
    edited = _follow_up(builder)
    assert "Spanish" in edited
    assert "French" not in edited
