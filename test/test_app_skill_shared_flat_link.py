"""Turning one app off keeps the flat skill link another app's same-named skill holds."""

from __future__ import annotations

import os

from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture

from kiro_crew.apps import bridges
from kiro_crew.apps.bridges_sources import _skills_dir
from kiro_crew.apps.manager import app_dir, install_app
from kiro_crew.apps.manifest import AppManifest


def _install_with_skill(tmp_path, name):
    src = _make_app_source(tmp_path, name=name, skills=["skills/shared"])
    (src / "skills" / "shared").mkdir(parents=True)
    (src / "skills" / "shared" / "SKILL.md").write_text("---\nname: shared\n---\n")
    assert install_app(src).ok
    return AppManifest.from_json_file(app_dir(name) / "app.json")


def test_deregistering_the_flat_link_owner_hands_it_to_the_other_app(tmp_path, app_home):
    first = _install_with_skill(tmp_path, "app-a")
    second = _install_with_skill(tmp_path, "app-b")
    bridges._register_skills("app-a", first, app_dir("app-a"))
    bridges._register_skills("app-b", second, app_dir("app-b"))
    flat = _skills_dir() / "shared"
    assert os.path.realpath(flat) == os.path.realpath(app_dir("app-b") / "skills" / "shared")

    bridges._deregister_skills("app-b")

    assert os.path.realpath(flat) == os.path.realpath(app_dir("app-a") / "skills" / "shared")
    assert not (_skills_dir() / "app-b").exists()

    bridges._deregister_skills("app-a")
    assert not flat.exists() and not flat.is_symlink()
