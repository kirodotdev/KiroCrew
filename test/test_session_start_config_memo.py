"""A new session's first message reads its config from the config memo.

``build_session_context`` (``context_assembly/session_start.py``) reads the config
once for the gates it applies, and once on the minimal-context path. Its caller
``build_message`` also reads it for the sub-agent cap figure (``_live_cap_figure``)
and for the widget density (``_resolve_prompt_templates``), both in
``context_assembly/agent_spec.py``. Each of the four reads goes through
``load_memo.memoized``, so a repeat build with the config unchanged rebuilds nothing
from these two files, and an edit to the config file reaches the next build. Loads are
counted by the file that called ``KiroCrewConfig.load``, so a load made by another
module does not move these counts.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest

from kiro_crew import context as ctx
from kiro_crew import resource_status
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

_SESSION = "dashboard:session-start-memo"
_START = str(Path("context_assembly", "session_start.py"))
_SPEC = str(Path("context_assembly", "agent_spec.py"))


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    load_memo.forget()
    yield home
    load_memo.forget()


class _FrozenClock(datetime):
    """A ``datetime`` whose ``now()`` does not advance.

    The built text carries a minute-resolution date line, so two builds that
    straddle a minute boundary differ in that line alone.
    """

    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime(2026, 1, 1, 12, 0).replace(tzinfo=tz)


@pytest.fixture(autouse=True)
def _quiet_host(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the clock and the host readings the built text quotes.

    Builds below are compared for equality: every build reads one instant, and a
    busy runner's free memory, load or task count differs from one build to the
    next. The config load stays real. The pins sit on the floor patch stack, so a
    test's own ``monkeypatch.undo()`` does not lift them.
    """
    _floor_monkeypatch.setattr(ctx, "datetime", _FrozenClock)
    _floor_monkeypatch.setattr(resource_status, "_read_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_measured_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_load_per_cpu", lambda _cpu_count: 0.1)
    _floor_monkeypatch.setattr(resource_status, "_read_agent_slice_tasks", lambda: (-1, -1, -1))
    _floor_monkeypatch.setattr(resource_status, "_memory_limit_out_of_view", lambda: False)
    _floor_monkeypatch.setattr(resource_status, "read_memory_pressure_level", lambda: None)
    _floor_monkeypatch.setattr(resource_status, "adaptive_exec_cap", lambda: 0)


def _write_config(home: Path, **fields: object) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    for key, value in fields.items():
        section, field = key.split("__")
        data.setdefault(section, {})[field] = value
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _callers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the calling file of every full config rebuild, leaving the real ``load``
    bound (the memo answers only for the real loader)."""
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        callers.append(frame.f_back.f_code.co_filename if frame and frame.f_back else "")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return callers


def _from(callers: list[str], site: str) -> list[str]:
    return [caller for caller in callers if caller.endswith(site)]


def _builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _first_message(builder: ContextBuilder) -> str:
    msg, _ = builder.build_message("check the dock", True, session_key=_SESSION)
    return msg


def _minimal(builder: ContextBuilder) -> str:
    return builder.build_session_context(_SESSION, minimal_context=True)


def test_a_warm_first_message_rebuilds_no_config_from_the_two_files(
    data_home, tmp_path, monkeypatch
):
    builder = _builder(tmp_path)
    # The first loads may write normalized fields back, which is a change to the file;
    # from then on the file is what the memo sees on every build.
    first = _first_message(builder)
    assert _first_message(builder) == first
    callers = _callers(monkeypatch)
    repeat = _first_message(builder)
    assert _from(callers, _START) == []
    assert _from(callers, _SPEC) == []
    assert repeat == first


def test_a_warm_minimal_build_rebuilds_no_config_at_all(data_home, tmp_path, monkeypatch):
    builder = _builder(tmp_path)
    first = _minimal(builder)
    assert _minimal(builder) == first
    callers = _callers(monkeypatch)
    repeat = _minimal(builder)
    assert callers == []
    assert repeat == first


def test_the_sub_agent_ceiling_edit_reaches_the_next_cap_figure(data_home):
    _write_config(data_home, agent__max_subagents=5)
    assert ctx.ContextBuilder._live_cap_figure() == "5 (configured ceiling)"
    _write_config(data_home, agent__max_subagents=7)
    assert ctx.ContextBuilder._live_cap_figure() == "7 (configured ceiling)"


def test_the_widget_density_edit_reaches_the_next_template(data_home):
    _write_config(data_home, dashboard__widget_density="more")
    more = ContextBuilder._resolve_prompt_templates("{{WIDGET_BLOCK}}", "dashboard:density")
    _write_config(data_home, dashboard__widget_density="less")
    less = ContextBuilder._resolve_prompt_templates("{{WIDGET_BLOCK}}", "dashboard:density")
    assert more and less and more != less


def test_the_ui_language_edit_reaches_the_next_minimal_build(data_home, tmp_path):
    builder = _builder(tmp_path)
    _write_config(data_home, dashboard__language="de")
    assert "[UI LANGUAGE] de" in _minimal(builder)
    _write_config(data_home, dashboard__language="fr")
    again = _minimal(builder)
    assert "[UI LANGUAGE] fr" in again
    assert "[UI LANGUAGE] de" not in again


def test_a_memory_toggle_edit_reaches_the_next_session_start(data_home, tmp_path):
    memory = MemoryStore(workspace=tmp_path / "ws")
    memory.write_preferences("# User Preferences\n\n- Prefers tabs over spaces\n")
    builder = ContextBuilder(
        memory=memory,
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )
    assert "Prefers tabs over spaces" in builder.build_session_context(_SESSION)
    _write_config(data_home, memory__inject_memory=False)
    assert "Prefers tabs over spaces" not in builder.build_session_context(_SESSION)


def test_a_replaced_loader_is_asked_on_every_build(data_home, tmp_path, monkeypatch):
    builder = _builder(tmp_path)
    asked: list[int] = []
    real = KiroCrewConfig.load.__func__

    def counting(cls):
        asked.append(1)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(counting))
    _minimal(builder)
    one_build = len(asked)
    assert one_build >= 1
    _minimal(builder)
    assert len(asked) == 2 * one_build
    ctx.ContextBuilder._live_cap_figure()
    before = len(asked)
    ctx.ContextBuilder._live_cap_figure()
    assert len(asked) == before + 1


def test_a_load_that_raises_is_handled_as_before(data_home, tmp_path, monkeypatch):
    builder = _builder(tmp_path)

    def broken(cls):
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(broken))
    # The cap figure answers its fallback text; the other two sites let the error out.
    assert ctx.ContextBuilder._live_cap_figure() == "several"
    with pytest.raises(RuntimeError, match="config unreadable"):
        ContextBuilder._resolve_prompt_templates("{{WIDGET_BLOCK}}", "dashboard:broken")
    with pytest.raises(RuntimeError, match="config unreadable"):
        _minimal(builder)


def test_the_units_leave_the_shared_entry_as_a_fresh_load_reads_it(data_home, tmp_path):
    builder = _builder(tmp_path)
    for unit in (_first_message, _minimal):
        unit(builder)
        unit(builder)
        shared = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
        assert repr(shared) == repr(KiroCrewConfig.load())
