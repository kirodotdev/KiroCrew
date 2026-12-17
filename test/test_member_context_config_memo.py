"""A member chat's context build reads its config from the config memo.

``member_soul``, ``build_member_section`` and the ``cfg is None`` arm of
``_config_scoped_groups`` each rebuilt the whole settings tree with
``KiroCrewConfig.load()`` on every member turn. They go through
``load_memo.memoized`` under the shared ``context.config`` entry, so a repeat
build with the config unchanged rebuilds nothing from these three functions, and
an edit to the config file reaches the next call. Rebuilds are counted by the
function that asked for them, so a load made by any other caller does not move
the counts.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import context as ctx
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import member as member_owner
from kiro_crew.members import write_member_soul
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

_MEMBER = "ada"
_SITES = frozenset({"member_soul", "build_member_section", "_config_scoped_groups"})


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    _invalidate_config_cache()
    load_memo.forget()
    _write_config(home, agents={_MEMBER: {"kiro_agent": "kirocrew", "description": "Ada first"}})
    write_member_soul(_MEMBER, member=_MEMBER, text="ADA_SOUL_TEXT", voice=True)
    yield home
    load_memo.forget()
    _invalidate_config_cache()


def _write_config(home: Path, **sections: object) -> None:
    config = home / "config.json"
    data = json.loads(config.read_text()) if config.exists() else {}
    data.update(sections)
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(data))
    replace_with_retry(staged, config)


def _site_loads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the asking function of each full config rebuild made from the three sites,
    leaving the real ``load`` bound (the memo answers only for the real loader)."""
    callers: list[str] = []
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        asker = frame.f_back.f_code.co_name if frame and frame.f_back else ""
        if asker in _SITES:
            callers.append(asker)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return callers


def _all_three() -> tuple[tuple[str, bool], str, frozenset[str] | None]:
    return (
        member_owner.member_soul(_MEMBER, member_is_id=False),
        member_owner.build_member_section(_MEMBER),
        ctx._config_scoped_groups(None),
    )


def _builder(tmp_path: Path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def test_a_repeat_member_read_rebuilds_no_config_from_the_three_sites(data_home, monkeypatch):
    first = _all_three()
    assert _all_three() == first
    callers = _site_loads(monkeypatch)
    repeat = _all_three()
    assert callers == []
    assert repeat == first


def test_a_repeat_member_chat_build_rebuilds_no_config_from_the_three_sites(
    data_home, tmp_path, monkeypatch
):
    builder = _builder(tmp_path)

    def build() -> str:
        message, _ = builder.build_message(
            "check the dock", True, session_key="dashboard:member-ada", member=_MEMBER
        )
        return message

    build()
    build()
    callers = _site_loads(monkeypatch)
    message = build()
    assert callers == []
    assert "ADA_SOUL_TEXT" in message
    assert "Ada first" in message


def test_the_member_section_and_soul_read_as_before(data_home):
    (text, voice), section, groups = _all_three()
    assert (text, voice) == ("ADA_SOUL_TEXT", True)
    assert "Ada first" in section and "ADA_SOUL_TEXT" in section
    assert groups is None


def test_an_unknown_member_resolves_and_refuses_as_before(data_home):
    assert member_owner.member_soul("nobody", member_is_id=False) == ("", False)
    assert member_owner.member_soul("nobody", member_is_id=True) == ("", False)
    assert member_owner.build_member_section("nobody") == ""
    with pytest.raises((ctx.MemberSlugError, ValueError)):
        member_owner.build_member_section("nobody", strict=True)
    with pytest.raises((ctx.MemberSlugError, ValueError)):
        member_owner.build_member_section(_MEMBER, strict=True)


def test_an_edited_config_reaches_the_next_member_read(data_home):
    assert _all_three()[2] is None
    assert "Ada first" in _all_three()[1]
    _write_config(
        data_home,
        agents={_MEMBER: {"kiro_agent": "kirocrew", "description": "Ada second"}},
        memory={"inject_lessons": False},
    )
    soul, section, groups = _all_three()
    assert "Ada second" in section and "Ada first" not in section
    assert groups is not None and ctx.CONTEXT_GROUP_LESSONS not in groups
    assert soul == ("ADA_SOUL_TEXT", True)
    _write_config(data_home, agents={})
    assert member_owner.member_soul(_MEMBER, member_is_id=False) == ("", False)
    assert member_owner.build_member_section(_MEMBER) == ""


def test_a_replaced_loader_is_asked_every_time(data_home, monkeypatch):
    asked: list[str] = []
    real = KiroCrewConfig.load.__func__

    def counting(cls):
        frame = sys._getframe(1)
        if frame.f_code.co_name == "memoized":
            frame = frame.f_back
        if frame is not None and frame.f_code.co_name in _SITES:
            asked.append(frame.f_code.co_name)
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(counting))
    assert member_owner.member_soul(_MEMBER, member_is_id=False) == ("ADA_SOUL_TEXT", True)
    member_owner.member_soul(_MEMBER, member_is_id=False)
    member_owner.build_member_section(_MEMBER)
    member_owner.build_member_section(_MEMBER)
    ctx._config_scoped_groups(None)
    ctx._config_scoped_groups(None)
    assert asked == [
        "member_soul",
        "member_soul",
        "build_member_section",
        "build_member_section",
        "_config_scoped_groups",
        "_config_scoped_groups",
    ]


def test_the_three_reads_leave_the_shared_config_unchanged(data_home):
    def shared() -> KiroCrewConfig:
        return load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c)

    def snapshot(cfg: KiroCrewConfig) -> str:
        return json.dumps(cfg.to_dict(), sort_keys=True, default=repr)

    cfg = shared()
    before = snapshot(cfg)
    _all_three()
    member_owner.member_soul(_MEMBER, member_is_id=True)
    assert shared() is cfg
    assert snapshot(cfg) == before
