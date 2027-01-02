"""A repeat ``GET /api/skills/-/budget`` does not resolve an unchanged skill's path again.

The row's ``origin`` tag takes two path tests: the loader's ``_is_user_authored`` and
the handler's own ``<data home>/apps`` check. Both are answered from loader memos
keyed per ``(path, stat fingerprint)``, so a second request over the same files
resolves none of them, and a file that changes is resolved again.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest
from skills_helpers import _settled

from kiro_crew import skills_selection
from kiro_crew.dashboard.handlers import skill_budget
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills_builtin_provenance import _record_builtin_provenance
from kiro_crew.testing.links import make_dir_link

_USER_SKILLS = 30


def _write_skill(skill_dir: Path, name: str) -> Path:
    # Dated in the past so the catalog sees a settled tree, not one still being written.
    old = time.time() - 3600
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(
        f"---\nname: {name}\ndescription: {name}\n---\n\nbody\n", encoding="utf-8"
    )
    os.utime(skill_file, (old, old))
    os.utime(skill_dir, (old, old))
    return skill_file


@pytest.fixture
def seeded(tmp_path, monkeypatch, close_skills_loaders):
    """A data home with user skills, one builtin-synced skill and one app-linked skill."""
    home = tmp_path / "home"
    crew = home / ".kiro" / "crew"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setattr(Path, "home", lambda: home)
    skills_root = crew / "skills"
    for i in range(_USER_SKILLS):
        _write_skill(skills_root / f"mine-{i:03d}", f"mine-{i:03d}")
    _record_builtin_provenance(_write_skill(skills_root / "synced", "synced").parent)
    app_file = _write_skill(crew / "apps" / "some-app" / "skills" / "app-helper", "app-helper")
    # The app's copy carries the sync's marker too, so only the apps test tells it apart.
    _record_builtin_provenance(app_file.parent)
    make_dir_link(skills_root / "app-helper", app_file.parent)
    loader = _settled(SkillsLoader(skills_path=skills_root, install_builtins=False))
    return loader, skills_root


def _count_resolutions(monkeypatch) -> list[str]:
    """Every path the two origin tests hand ``os.path.realpath`` from here on.

    Only those two callers on this thread count: the catalog's refresh thread
    resolves the same skill paths on its own schedule, and this test is about the
    budget request.
    """
    callers = {skill_budget._origin.__code__, skills_selection._is_user_authored.__code__}
    thread = threading.get_ident()
    asked: list[str] = []
    real = os.path.realpath

    def counting(path, *args, **kwargs):
        if threading.get_ident() == thread and sys._getframe(1).f_code in callers:
            asked.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counting)
    return asked


def _origins(loader) -> dict[str, str]:
    return {r["key"]: r["origin"] for r in skill_budget._compute_budget(loader)["rows"]}


def test_repeat_request_resolves_no_unchanged_skill(seeded, monkeypatch):
    loader, _skills_root = seeded
    asked = _count_resolutions(monkeypatch)
    first = skill_budget._compute_budget(loader)
    origins = {r["key"]: r["origin"] for r in first["rows"]}
    assert origins.pop("synced") == "builtin"
    assert origins.pop("app-helper") == "app"
    assert set(origins.values()) == {"user"} and len(origins) == _USER_SKILLS

    # The catalog walk told who wrote each row, so only the shipped ones are resolved, to ask
    # whether an app registered them.
    assert {Path(path).parent.name for path in asked} == {"synced", "app-helper"}
    asked.clear()

    second = skill_budget._compute_budget(loader)

    assert second["rows"] == first["rows"]
    assert asked == [], f"{len(asked)} skill paths resolved on a repeat request"


def test_a_replaced_skill_file_gets_its_new_origin(seeded):
    # One served path, two files: a link into an installed app's tree, then a
    # synced copy of its own. The new file's fingerprint is a new memo key.
    # ``unlink`` removes a Windows junction as well as a symlink.
    loader, skills_root = seeded
    assert _origins(loader)["app-helper"] == "app"

    (skills_root / "app-helper").unlink()
    _record_builtin_provenance(_write_skill(skills_root / "app-helper", "app-helper").parent)

    assert _origins(loader)["app-helper"] == "builtin"
