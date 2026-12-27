"""A follow-up ``build_message`` reads the turn rail's config from the config memo.

Every chat turn builds one message. On that path the resource probe
(``resource_status._load_config``), the pinned-memory mode
(``pinned_memory.configured_mode``) and the memory provider route
(``memory_provider.resolver._load_config``) each rebuilt the whole settings tree.
They go through ``load_memo.memoized``, so a repeat build with the config unchanged
rebuilds nothing from these modules, and an edit to the config file reaches the
next build. Loads are counted by the file that called ``KiroCrewConfig.load``, so a
load made by another module does not move these counts.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import pinned_memory, resource_status
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

_SESSION = "dashboard:turn-rail-memo"
_SITES = (
    str(Path("kiro_crew", "resource_status.py")),
    str(Path("kiro_crew", "pinned_memory.py")),
    str(Path("kiro_crew", "memory_provider", "resolver.py")),
)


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


def _write_config(home: Path, **memory_and_agent: object) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    for key, value in memory_and_agent.items():
        section, field = key.split("__")
        data.setdefault(section, {})[field] = value
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _site_loads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the calling file of each full config rebuild made from the three sites,
    leaving the real ``load`` bound (the memo answers only for the real loader)."""
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        caller = frame.f_back.f_code.co_filename if frame and frame.f_back else ""
        if caller.endswith(_SITES):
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


def test_a_repeat_follow_up_rebuilds_no_config_from_the_turn_rail(
    data_home, tmp_path, monkeypatch, frozen_prompt_clock
):
    _write_config(data_home, memory__inject_lessons_per_turn="enforce")
    builder = _builder(tmp_path)
    # The first load may write normalized fields back, which is a change to the file;
    # from then on the file is what the memo sees on every build.
    first = _follow_up(builder)
    assert _follow_up(builder) == first
    callers = _site_loads(monkeypatch)
    repeat = _follow_up(builder)
    assert callers == []
    assert repeat == first


def test_an_edited_config_reaches_the_next_build(data_home, tmp_path, monkeypatch):
    _write_config(data_home, agent__resource_pressure_gb=6.0, agent__resource_critical_gb=3.0)
    builder = _builder(tmp_path)
    seen: list[tuple[float, float]] = []
    real = resource_status._resolve_thresholds

    def recording(cfg):
        seen.append(real(cfg))
        return seen[-1]

    monkeypatch.setattr(resource_status, "_resolve_thresholds", recording)
    _follow_up(builder)
    _follow_up(builder)
    assert seen[-1] == (6.0, 3.0)
    assert pinned_memory.configured_mode() == pinned_memory.MODE_ENFORCE
    _write_config(
        data_home,
        agent__resource_pressure_gb=9.0,
        agent__resource_critical_gb=4.0,
        memory__pinned_memory="off",
    )
    _follow_up(builder)
    assert seen[-1] == (9.0, 4.0)
    assert pinned_memory.configured_mode() == pinned_memory.MODE_OFF
