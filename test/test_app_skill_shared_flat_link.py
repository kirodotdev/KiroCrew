"""Turning one app off keeps the flat skill link another app's same-named skill holds."""

from __future__ import annotations

import os
import shutil
import sys

import pytest
from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture

from kiro_crew import platform_compat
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


def test_a_user_folder_holding_the_same_name_does_not_take_the_flat_link(tmp_path, app_home):
    first = _install_with_skill(tmp_path, "app-a")
    second = _install_with_skill(tmp_path, "app-b")
    bridges._register_skills("app-a", first, app_dir("app-a"))
    bridges._register_skills("app-b", second, app_dir("app-b"))
    user_target = tmp_path / "user-skill"
    user_target.mkdir()
    user_dir = _skills_dir() / "aaa-user"  # sorts before app-a
    user_dir.mkdir()
    platform_compat.symlink_or_junction(str(user_target), str(user_dir / "shared"))

    bridges._deregister_skills("app-b")

    flat = _skills_dir() / "shared"
    assert os.path.realpath(flat) == os.path.realpath(app_dir("app-a") / "skills" / "shared")


def test_a_dangling_link_in_an_installed_app_is_not_handed_the_flat_link(tmp_path, app_home):
    first = _install_with_skill(tmp_path, "app-a")
    second = _install_with_skill(tmp_path, "app-b")
    third = _install_with_skill(tmp_path, "app-c")
    for name, manifest in (("app-a", first), ("app-b", second), ("app-c", third)):
        bridges._register_skills(name, manifest, app_dir(name))
    flat = _skills_dir() / "shared"
    # Make the link of the app that sorts first dangle: its skill directory is gone.
    shutil.rmtree(app_dir("app-a") / "skills" / "shared")

    bridges._deregister_skills("app-c")  # the last to register owns the flat link

    assert os.path.realpath(flat) == os.path.realpath(app_dir("app-b") / "skills" / "shared")


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows cannot hold a backslash in one file name"
)
def test_a_file_with_an_invalid_app_name_does_not_stop_the_handover(tmp_path, app_home):
    first = _install_with_skill(tmp_path, "app-a")
    second = _install_with_skill(tmp_path, "app-b")
    bridges._register_skills("app-a", first, app_dir("app-a"))
    bridges._register_skills("app-b", second, app_dir("app-b"))
    (_skills_dir() / "aaa\\odd").write_text("not an app")
    flat = _skills_dir() / "shared"

    bridges._deregister_skills("app-b")

    assert os.path.realpath(flat) == os.path.realpath(app_dir("app-a") / "skills" / "shared")
    assert not (_skills_dir() / "app-b").exists()
