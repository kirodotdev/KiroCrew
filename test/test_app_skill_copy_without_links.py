"""An app skill is copied in where the data home's filesystem holds no links.

Linux refuses ``symlink()`` on FAT and exFAT with EPERM. The link helper is made to
raise that for links under the skills folder, standing for such a mount.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import socket
import stat
import sys
import types

import pytest
from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture

from kiro_crew import platform_compat, skills_selection
from kiro_crew.apps import bridges
from kiro_crew.apps.bridges_sources import _skills_dir
from kiro_crew.apps.manager import app_dir, install_app
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard.handlers import skill_budget

#: The documented marker name (skills.md, "Telling Where a Skill Came From").
_APP_SKILL_COPY_MARKER = ".app-skill-copy"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows falls back to a junction, never to a copy"
)


@pytest.fixture
def no_links(monkeypatch):
    """Refuse every link under the skills folder the way a FAT mount does."""
    real = platform_compat.symlink_or_junction
    refused = {"errno": errno.EPERM}

    def link(target, link_path):
        if os.path.abspath(link_path).startswith(os.path.abspath(_skills_dir())):
            raise OSError(refused["errno"], os.strerror(refused["errno"]), str(link_path))
        real(target, link_path)

    monkeypatch.setattr(platform_compat, "symlink_or_junction", link)
    return refused


def _install(tmp_path, name="app-a", skills=("guide",)):
    src = _make_app_source(tmp_path, name=name, skills=[f"skills/{s}" for s in skills])
    for skill in skills:
        (src / "skills" / skill).mkdir(parents=True)
        (src / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\n---\nv1\n")
    assert install_app(src).ok
    return AppManifest.from_json_file(app_dir(name) / "app.json")


def test_a_refused_link_registers_a_marked_copy(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    source = app_dir("app-a") / "skills" / "guide"
    (source / "scripts").mkdir()
    (source / "scripts" / "run.sh").write_text("#!/bin/sh\n")
    run = source / "scripts" / "run.sh"
    run.chmod(run.stat().st_mode | stat.S_IXUSR)
    left_out: list[str] = []

    registered = bridges._register_skills("app-a", manifest, app_dir("app-a"), left_out=left_out)

    copy = _skills_dir() / "app-a" / "guide"
    assert registered == ["app-a/guide"] and left_out == []
    assert not copy.is_symlink() and (copy / _APP_SKILL_COPY_MARKER).is_file()
    assert (copy / "SKILL.md").read_text().endswith("v1\n")
    assert os.stat(copy / "scripts" / "run.sh").st_mode & 0o100
    # No flat entry: the catalog would list a second copy as a second skill.
    assert not os.path.lexists(_skills_dir() / "guide")
    links = json.loads((_skills_dir() / ".app-skill-links.json").read_text())["links"]
    assert links == {"app-a/guide": {"app": "app-a"}}


def test_a_second_registration_refreshes_the_copy(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    copy = _skills_dir() / "app-a" / "guide"
    (copy / "stale.txt").write_text("left over")
    (app_dir("app-a") / "skills" / "guide" / "SKILL.md").write_text("---\nname: guide\n---\nv2\n")

    assert bridges._register_skills("app-a", manifest, app_dir("app-a")) == ["app-a/guide"]

    assert (copy / "SKILL.md").read_text().endswith("v2\n")
    assert not (copy / "stale.txt").exists()


def test_reconcile_sweeps_the_copy_of_a_dropped_skill(tmp_path, app_home, no_links):
    manifest = _install(tmp_path, skills=("guide", "old"))
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    assert (_skills_dir() / "app-a" / "old" / _APP_SKILL_COPY_MARKER).is_file()
    app_json = app_dir("app-a") / "app.json"
    data = json.loads(app_json.read_text())
    data["skills"] = ["skills/guide"]
    app_json.write_text(json.dumps(data))
    unmarked = _skills_dir() / "app-a" / "users-own"
    unmarked.mkdir()

    bridges.reconcile_app_skills("app-a")

    assert not (_skills_dir() / "app-a" / "old").exists()
    assert (_skills_dir() / "app-a" / "guide" / "SKILL.md").is_file()
    assert unmarked.is_dir()


def test_deregistration_removes_the_copy_and_keeps_an_unmarked_folder(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    unmarked = _skills_dir() / "app-a" / "users-own"
    unmarked.mkdir()

    bridges._deregister_skills("app-a")

    assert not (_skills_dir() / "app-a" / "guide").exists()
    assert unmarked.is_dir()


def test_a_link_inside_the_skill_is_not_followed(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not the app's")
    source = app_dir("app-a") / "skills" / "guide"
    os.symlink(outside / "secret.txt", source / "file-link.txt")
    os.symlink(outside, source / "dir-link")

    assert bridges._register_skills("app-a", manifest, app_dir("app-a")) == ["app-a/guide"]

    copy = _skills_dir() / "app-a" / "guide"
    assert not os.path.lexists(copy / "file-link.txt")
    assert not os.path.lexists(copy / "dir-link")


def test_a_skill_folder_outside_the_app_copies_nothing(tmp_path, app_home):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("x")
    dest = tmp_path / "dest"

    with pytest.raises(OSError):
        bridges._copy_app_skill(outside, dest, str(app_dir("app-a")))
    assert not os.path.lexists(dest / "SKILL.md")


def test_the_copy_goes_once_its_source_is_gone(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    assert (_skills_dir() / "app-a" / "guide" / "SKILL.md").is_file()
    shutil.rmtree(app_dir("app-a") / "skills" / "guide")
    left_out: list[str] = []

    assert bridges._register_skills("app-a", manifest, app_dir("app-a"), left_out=left_out) == []

    assert not os.path.lexists(_skills_dir() / "app-a" / "guide")
    assert "directory not found" in left_out[0]


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads a mode-000 folder"
)
def test_a_folder_the_copy_cannot_read_fails_the_copy(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    hidden = app_dir("app-a") / "skills" / "guide" / "scripts"
    hidden.mkdir()
    (hidden / "run.sh").write_text("#!/bin/sh\n")
    hidden.chmod(0)
    left_out: list[str] = []
    try:
        registered = bridges._register_skills(
            "app-a", manifest, app_dir("app-a"), left_out=left_out
        )
    finally:
        hidden.chmod(0o700)

    assert registered == []
    assert not os.path.lexists(_skills_dir() / "app-a" / "guide")
    assert "the copy failed" in left_out[0]


def test_a_hard_linked_skill_file_needs_the_record(tmp_path, app_home, no_links, monkeypatch):
    manifest = _install(tmp_path)
    skill_file = app_dir("app-a") / "skills" / "guide" / "SKILL.md"
    os.link(skill_file, tmp_path / "second-name")
    left_out: list[str] = []

    assert bridges._register_skills("app-a", manifest, app_dir("app-a"), left_out=left_out) == []
    assert "the copy failed" in left_out[0]
    assert not os.path.lexists(_skills_dir() / "app-a" / "guide")

    from kiro_crew import skills_discovery

    monkeypatch.setattr(skills_discovery, "_recorded_bytes_match", lambda path, data: True)
    assert bridges._register_skills("app-a", manifest, app_dir("app-a")) == ["app-a/guide"]
    assert (_skills_dir() / "app-a" / "guide" / "SKILL.md").read_text().endswith("v1\n")


def test_a_socket_in_the_skill_is_left_out(tmp_path, app_home, no_links, monkeypatch):
    manifest = _install(tmp_path)
    source = app_dir("app-a") / "skills" / "guide"
    sock = socket.socket(socket.AF_UNIX)
    # A short relative bind: AF_UNIX paths are capped near 108 bytes.
    with monkeypatch.context() as m:
        m.chdir(source)
        sock.bind("s.sock")
    try:
        registered = bridges._register_skills("app-a", manifest, app_dir("app-a"))
    finally:
        sock.close()

    assert registered == ["app-a/guide"]
    copy = _skills_dir() / "app-a" / "guide"
    assert (copy / "SKILL.md").is_file() and not os.path.lexists(copy / "s.sock")


def test_the_inject_toggle_refuses_the_copy(tmp_path, app_home, no_links):
    from kiro_crew.skills import SkillsLoader

    manifest = _install(tmp_path)
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    skill_file = _skills_dir() / "app-a" / "guide" / "SKILL.md"
    before = skill_file.read_bytes()
    loader = SkillsLoader(skills_path=_skills_dir(), install_builtins=False)

    assert loader.set_inject_on_trigger("app-a/guide", False) is False
    assert skill_file.read_bytes() == before


def test_a_nested_linked_skill_file_fails_the_copy(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    nested = app_dir("app-a") / "skills" / "guide" / "inner"
    nested.mkdir()
    (nested / "real.md").write_text("---\nname: inner\n---\n")
    os.symlink("real.md", nested / "SKILL.md")
    left_out: list[str] = []

    assert bridges._register_skills("app-a", manifest, app_dir("app-a"), left_out=left_out) == []

    assert "inner/SKILL.md" in left_out[0]
    assert not os.path.lexists(_skills_dir() / "app-a" / "guide")


def test_the_skills_listing_marks_the_copy_not_owned(tmp_path, app_home, no_links, monkeypatch):
    from kiro_crew.skills import SkillsLoader

    manifest = _install(tmp_path)
    (app_dir("app-a") / "skills" / "guide" / "SKILL.md").write_text(
        "---\nname: guide\ndescription: A guide.\n---\nv1\n"
    )
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    loader = SkillsLoader(skills_path=_skills_dir(), install_builtins=False)
    # The app is installed, not enabled; the catalog hides a disabled app's skills.
    monkeypatch.setattr(loader, "_get_disabled_app_names", frozenset)

    rows = [r for r in loader.list_skills() if r["path"].endswith("guide/SKILL.md")]
    assert rows and all(r["owned"] is False for r in rows)


def test_another_link_error_is_not_copied_around(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    no_links["errno"] = errno.EACCES
    left_out: list[str] = []

    assert bridges._register_skills("app-a", manifest, app_dir("app-a"), left_out=left_out) == []

    assert not os.path.lexists(_skills_dir() / "app-a" / "guide")
    assert "the link failed" in left_out[0]


def test_the_copy_is_the_apps_skill_not_the_users(tmp_path, app_home, no_links):
    manifest = _install(tmp_path)
    bridges._register_skills("app-a", manifest, app_dir("app-a"))
    skill_file = _skills_dir() / "app-a" / "guide" / "SKILL.md"
    loader = types.SimpleNamespace(_shipped_root_memo={}, _edition_extra_paths=())
    loader._is_user_authored = lambda row: skills_selection._is_user_authored(loader, row)

    row = {"key": "app-a/guide", "path": str(skill_file), "confine_root": None}
    assert loader._is_user_authored(row) is False
    assert skill_budget._origin(loader, "app-a/guide", skill_file, None) == "app"
