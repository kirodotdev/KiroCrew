"""App skills on a data home that refuses symlinks (FAT, exFAT on Linux): marked copies."""

from __future__ import annotations

import errno
import json
import os
import shutil
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

from kiro_crew import platform_compat, skills_discovery
from kiro_crew.apps import bridges
from kiro_crew.apps.bridges import _deregister_skills, _register_skills, reconcile_app_skills
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app
from kiro_crew.apps.manifest import AppManifest, Containment
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.constants import APP_SKILL_COPY_MARKER
from kiro_crew.dashboard.handlers import prompts, skill_budget
from kiro_crew.skills import SkillsLoader

APP = "test-app"
_make_link = platform_compat.symlink_or_junction  # the real one, before any test patches it


def _refuse_links(monkeypatch: pytest.MonkeyPatch, code: int = errno.EPERM) -> None:
    refused = Mock(side_effect=OSError(code, os.strerror(code)))
    monkeypatch.setattr(platform_compat, "symlink_or_junction", refused)


@pytest.fixture
def app_root(tmp_path, app_env, monkeypatch) -> Path:
    install_app(_make_app_source(tmp_path))
    _refuse_links(monkeypatch)  # in the data home the app is installed in
    return app_env["home"] / "apps" / APP


@pytest.fixture
def copy(app_env) -> Path:
    return app_env["home"] / "skills" / APP / "my-skill"  # where the app's one skill goes


def _register(app_root: Path, left_out: list[str] | None = None) -> list[str]:
    manifest = AppManifest.from_json_file(app_root / APP_MANIFEST_FILENAME)
    return _register_skills(APP, manifest, app_root, left_out=left_out)


def _declare(app_root: Path, *skills: str) -> None:
    path = app_root / APP_MANIFEST_FILENAME
    path.write_text(json.dumps({**json.loads(path.read_text()), "skills": list(skills)}))


def _listed(copy: Path) -> dict[str, dict[str, str]]:
    return json.loads((copy.parents[1] / ".app-skill-links.json").read_text())["links"]


def test_a_refused_link_registers_a_marked_copy(app_root, copy, tmp_path) -> None:
    _make_link(tmp_path, app_root / "skills" / "my-skill" / "linked")  # not the app's: left out
    assert _register(app_root, left_out := []) == [f"{APP}/my-skill"] and left_out == []
    assert not platform_compat.is_link_or_junction(copy)
    assert (copy / "SKILL.md").read_text().startswith("# My Skill")
    assert sorted(entry.name for entry in copy.iterdir()) == [APP_SKILL_COPY_MARKER, "SKILL.md"]
    assert not (copy.parents[1] / "my-skill").exists()  # it would list the skill twice
    assert _listed(copy) == {f"{APP}/my-skill": {"app": APP}}


def test_reconcile_refreshes_the_copy_and_sweeps_a_dropped_skill(app_root, copy) -> None:
    registered = _register(app_root)
    (app_root / "skills" / "my-skill" / "SKILL.md").write_text("# Second version")
    (copy / "gone.md").write_text("not in the app any more")
    assert reconcile_app_skills(APP, registered) == registered
    assert reconcile_app_skills(APP, []) == []  # tried, and nothing registered: not tried again
    assert (copy / "gone.md").exists()  # the start has just made the copy: not made twice
    assert reconcile_app_skills(APP) == registered
    assert (copy / "SKILL.md").read_text() == "# Second version" and len(os.listdir(copy)) == 2
    rename_with_retry(app_root / "skills" / "my-skill", app_root / "skills" / "renamed")
    _declare(app_root, "skills/renamed")
    assert reconcile_app_skills(APP) == [f"{APP}/renamed"]
    assert [entry.name for entry in copy.parent.iterdir()] == ["renamed"]
    _declare(app_root)  # the last skill dropped
    _make_link(app_root, copy.parent / "mine")  # enabling an app cannot tell whose link it is
    assert _register(app_root) == [] and (copy.parent / "mine").exists()
    assert reconcile_app_skills(APP) == [] and not copy.parent.exists()
    _make_link(app_root / "skills", copy.parent)  # as another app's flat link of this name
    _make_link(app_root, app_root / "skills" / "resource")
    assert reconcile_app_skills(APP) == [] and (app_root / "skills" / "resource").exists()


def test_a_copy_goes_with_its_source_not_on_a_failed_check(app_root, copy, monkeypatch) -> None:
    _register(app_root)
    shutil.rmtree(app_root / "skills" / "my-skill")
    with monkeypatch.context() as patched:
        patched.setattr(bridges, "contained_in_screened_root", lambda *_a: Containment.UNCHECKED)
        assert _register(app_root) == []
    assert copy.is_dir()
    assert reconcile_app_skills(APP) == [] and not copy.exists()


def test_deregister_removes_the_copy_and_keeps_an_unmarked_folder(app_root, copy) -> None:
    # "auto" is reserved in the skills root only: the app's own copy of it goes too.
    shutil.copytree(app_root / "skills" / "my-skill", app_root / "skills" / "auto")
    _declare(app_root, "skills/my-skill", "skills/auto")
    assert _register(app_root) == [f"{APP}/my-skill", f"{APP}/auto"]
    (copy.parent / "sops").mkdir()
    assert _deregister_skills(APP) == 1
    assert [entry.name for entry in copy.parent.iterdir()] == ["sops"]
    assert _listed(copy) == {} and (app_root / "skills" / "my-skill" / "SKILL.md").is_file()


@pytest.mark.parametrize("make", [Path.touch, Path.mkdir])
def test_a_failed_copy_or_a_link_error_leaves_nothing(app_root, copy, monkeypatch, make) -> None:
    def taken(*args, real=shutil.copytree, **kwargs) -> None:
        make(copy / "guide", exist_ok=True)  # as FAT has it, once Guide is copied
        real(*args, **kwargs)

    make(app_root / "skills" / "my-skill" / "guide")
    monkeypatch.setattr(shutil, "copytree", taken)
    assert _register(app_root, left_out := []) == [] and not copy.exists()
    monkeypatch.setattr(shutil, "copytree", Mock(side_effect=OSError(errno.ENOSPC, "disk full")))
    assert _register(app_root, left_out) == [] and not copy.exists()
    _refuse_links(monkeypatch, errno.EACCES)
    assert _register(app_root, left_out) == [] and not copy.exists()
    assert "copy failed ([" in left_out[0] and "exists" in left_out[0]
    assert "copy failed (disk full)" in left_out[1] and "link failed" in left_out[2]


@pytest.mark.parametrize("name", ["SKILL.md", "notes.md"])
def test_a_refused_file_is_not_copied(app_root, copy, monkeypatch, name) -> None:
    skill_md = app_root / "skills" / "my-skill" / "SKILL.md"
    (skill_md.parent / "notes.md").write_text("notes")
    os.link(skill_md.parent / name, app_root / "second-name")
    assert _register(app_root, left_out := []) == [] and not copy.exists()
    monkeypatch.setattr(skills_discovery, "_recorded_bytes_match", lambda *_a: True)  # recorded
    assert _register(app_root) == [f"{APP}/my-skill"]
    shutil.copytree(skill_md.parent, skill_md.parent / ".examples")  # the catalog skips it
    skill_md.unlink()
    _make_link(app_root, skill_md)  # left out of the copy, which then has no entry point
    assert _register(app_root, left_out) == [] and not copy.exists()
    assert f"{name} is a hard link" in left_out[0] and "SKILL.md is missing" in left_out[1]


def test_the_copy_is_the_apps_skill_not_the_users(app_root, copy) -> None:
    _register(app_root)
    with closing(SkillsLoader(install_builtins=False)) as loader:
        for key in ("my-skill", "my-skill/child"):  # a nested skill is the app's too
            skill_file = copy.parent / key / "SKILL.md"
            row = {"key": f"{APP}/{key}", "path": str(skill_file)}
            assert loader._is_user_authored(row) is False
            assert skill_budget._origin(loader, row["key"], skill_file, None) == "app"
        (copy / APP_SKILL_COPY_MARKER).unlink()
        assert loader._is_user_authored(row) is True


@pytest.mark.asyncio
async def test_the_dashboard_refuses_to_change_a_copy(app_root, copy, monkeypatch) -> None:
    _register(app_root)
    before = (copy / "SKILL.md").read_bytes()
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _request: True)
    body = {"name": f"{APP}/my-skill/child", "content": "# Mine"}  # the name is POST's
    with closing(SkillsLoader(install_builtins=False)) as loader:
        request = SimpleNamespace(
            match_info={"name": f"{APP}/my-skill"},
            app={"state": SimpleNamespace(context_builder=SimpleNamespace(skills=loader))},
            json=AsyncMock(return_value=body),
        )
        detail, create = prompts.api_skill_detail, prompts.api_skills_create
        for request.method, handler in (("PUT", detail), ("DELETE", detail), ("POST", create)):
            response = await handler(request)
            answer = json.loads(response.body)
            assert (response.status, answer["code"]) == (409, "app_skill_copy")
            assert "the app's own folder" in answer["error"]
        assert loader.set_inject_on_trigger(f"{APP}/my-skill", False) is False
    assert (copy / "SKILL.md").read_bytes() == before and not (copy / "child").exists()
