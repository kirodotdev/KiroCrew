"""The four lesson mode reads take their field from the config memo.

``memory_rule_authority``, ``memory_lesson_fold``, ``memory_relevance_rule`` and
``memory_lesson_topic_index`` each read one ``memory`` field through
``configured_mode()``, and the member session-start build calls all four. They go
through ``load_memo.memoized``, so a repeat read with the config unchanged rebuilds
nothing from these modules. Loads are counted by the file that called
``KiroCrewConfig.load``, so a load made by another module does not move the counts.
"""

from __future__ import annotations

import importlib
import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from member_memory_helpers import env as _member_env

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, memory_sections, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

_CASES = (
    (
        "memory_rule_authority",
        "rule_authority_order",
        memory_sections.rule_authority_order_mode_from,
    ),
    ("memory_lesson_fold", "lesson_fold", memory_sections.lesson_fold_mode_from),
    ("memory_relevance_rule", "relevance_rule", memory_sections.relevance_rule_mode_from),
    (
        "memory_lesson_topic_index",
        "lesson_topic_index",
        memory_sections.lesson_topic_index_mode_from,
    ),
)
_MODULES = tuple(name for name, _field, _mode_from in _CASES)
_FILES = tuple(str(Path("kiro_crew", f"{name}.py")) for name in _MODULES)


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


def _write_memory_field(home: Path, field: str, value: object) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.setdefault("memory", {})[field] = value
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _loads_from(monkeypatch: pytest.MonkeyPatch, files: tuple[str, ...] | None = None) -> list[str]:
    """Record the calling file of each full config rebuild (only those made from
    *files*, when given), leaving the real ``load`` bound (the memo answers only
    for the real loader)."""
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        caller = frame.f_back.f_code.co_filename if frame and frame.f_back else ""
        if files is None or caller.endswith(files):
            callers.append(caller)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return callers


def _module(name: str):
    return importlib.import_module(f"kiro_crew.{name}")


@pytest.mark.parametrize(("name", "field", "mode_from"), _CASES, ids=_MODULES)
def test_a_repeat_read_rebuilds_no_config(data_home, monkeypatch, name, field, mode_from):
    module = _module(name)
    _write_memory_field(data_home, field, "enforce")
    first = module.configured_mode()
    assert module.configured_mode() == first
    callers = _loads_from(monkeypatch)
    assert module.configured_mode() == first
    assert callers == []


def test_each_mode_is_read_from_its_own_field(data_home):
    rounds = (("off", "enforce", "off", "enforce"), ("off", "off", "enforce", "enforce"))
    for values in rounds:
        for (_name, field, _mode_from), value in zip(_CASES, values):
            _write_memory_field(data_home, field, value)
        for _ in range(2):
            assert tuple(_module(name).configured_mode() for name in _MODULES) == values


@pytest.mark.parametrize(("name", "field", "mode_from"), _CASES, ids=_MODULES)
def test_an_edited_field_reaches_the_next_read(data_home, name, field, mode_from):
    module = _module(name)
    _write_memory_field(data_home, field, "off")
    assert module.configured_mode() == "off"
    assert module.configured_mode() == "off"
    _write_memory_field(data_home, field, "enforce")
    assert module.configured_mode() == "enforce"
    _write_memory_field(data_home, field, "off")
    assert module.configured_mode() == "off"


@pytest.mark.parametrize(("name", "field", "mode_from"), _CASES, ids=_MODULES)
def test_a_replaced_loader_is_asked_on_every_read(monkeypatch, name, field, mode_from):
    module = _module(name)
    asked: list[str] = []
    values = iter(("enforce", "off", "enforce"))

    def stand_in():
        asked.append(field)
        return SimpleNamespace(memory=SimpleNamespace(**{field: next(values)}))

    monkeypatch.setattr(KiroCrewConfig, "load", stand_in)
    assert [module.configured_mode() for _ in range(3)] == ["enforce", "off", "enforce"]
    assert asked == [field] * 3


@pytest.mark.parametrize(("name", "field", "mode_from"), _CASES, ids=_MODULES)
def test_a_load_that_raises_gives_the_default_and_logs_on_every_read(
    monkeypatch, caplog, name, field, mode_from
):
    module = _module(name)

    def broken():
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", broken)
    with caplog.at_level(logging.DEBUG, logger=f"kiro_crew.{name}"):
        reads = [module.configured_mode() for _ in range(3)]
    assert reads == [mode_from(None)] * 3
    assert len([r for r in caplog.records if r.name == f"kiro_crew.{name}"]) == 3


@pytest.mark.parametrize(("name", "field", "mode_from"), _CASES, ids=_MODULES)
@pytest.mark.parametrize("stored", ["off", "shadow", "enforce", "unknown-mode", None])
def test_the_mode_is_what_the_field_maps_to(monkeypatch, name, field, mode_from, stored):
    module = _module(name)
    memory = SimpleNamespace() if stored is None else SimpleNamespace(**{field: stored})
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: SimpleNamespace(memory=memory))
    assert module.configured_mode() == mode_from(stored)


def test_a_member_session_start_rebuilds_no_config_from_the_four_modules(env, monkeypatch):
    from kiro_crew import context as ctx
    from kiro_crew.hooks import HookManager
    from kiro_crew.learn import LessonStore
    from kiro_crew.skills import SkillsLoader

    skills = SkillsLoader(skills_path=env.home / "empty-skills", install_builtins=False)
    try:
        builder = ctx.ContextBuilder(
            memory=env.state.context_builder.memory,
            skills=skills,
            lessons=LessonStore(base_dir=env.home / "lessons"),
            hooks=HookManager(),
        )
        monkeypatch.setattr(ctx, "agent_skill_globs", lambda agent: [])
        monkeypatch.setattr(ctx, "kiro_agents_dir", lambda: env.home / "empty-agents")
        monkeypatch.setitem(ctx._vector_stores, "member-alice", env.tiers["member-alice"])
        load_memo.forget()

        def start() -> str:
            return builder.build_session_context(
                member="alice",
                memory_store="member-alice",
                query_text="check the dock",
                _v2_essentials="",
            )

        # Two builds warm the memo. The built text is not compared: it carries the
        # clock, and this test is about the rebuild count.
        start()
        start()
        callers = _loads_from(monkeypatch, _FILES)
        start()
        assert callers == []
    finally:
        skills.close()
