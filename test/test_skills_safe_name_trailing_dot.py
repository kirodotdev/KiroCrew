"""On Windows a skill name with a trailing dot or space would name the plain skill."""

from __future__ import annotations

import pytest

import kiro_crew.skills as skills_mod
from kiro_crew.skills import SkillsLoader

_SKILL = "---\nname: {n}\ndescription: d\n---\nbody\n"


def _loader(tmp_path, *names):
    root = tmp_path / "skills"
    for n in names:
        (root / n).mkdir(parents=True)
        (root / n / "SKILL.md").write_text(_SKILL.format(n=n), encoding="utf-8")
    root.mkdir(exist_ok=True)
    return SkillsLoader(skills_path=root, install_builtins=False)


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(skills_mod, "_IS_WINDOWS", True, raising=False)


@pytest.mark.parametrize("name", ["foo.", "foo..", "foo ", "group./foo", "group/foo."])
def test_a_trailing_dot_or_space_name_is_refused_on_windows(windows, name):
    assert SkillsLoader._safe_name(name) is False


def test_a_trailing_dot_name_does_not_load_or_delete_the_plain_skill(windows, tmp_path):
    loader = _loader(tmp_path, "foo")
    assert loader.load_skill("foo.") is None
    assert loader.delete_skill("foo.") is False
    assert (tmp_path / "skills" / "foo" / "SKILL.md").is_file()


@pytest.mark.parametrize("name", ["foo", "foo.bar", "my-skill", "group/foo", ".hidden"])
def test_plain_names_stay_safe_on_windows(windows, name):
    assert SkillsLoader._safe_name(name) is True


def test_plain_skills_load_and_delete_on_windows(windows, tmp_path):
    loader = _loader(tmp_path, "foo", "foo.bar")
    assert loader.load_skill("foo.bar") is not None
    assert loader.delete_skill("foo") is True


def test_a_posix_skill_named_with_a_trailing_dot_still_loads_and_deletes(monkeypatch, tmp_path):
    monkeypatch.setattr(skills_mod, "_IS_WINDOWS", False, raising=False)
    loader = _loader(tmp_path, "foo.")
    assert loader.load_skill("foo.") is not None
    assert loader.delete_skill("foo.") is True
