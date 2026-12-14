"""A shipped skill the user deletes stays deleted until they restore it.

The gateway's builtin sync reinstalls every packaged skill whose directory is
missing. ``SkillsLoader.delete_skill`` records a deleted shipped skill in
``.uninstalled-builtins.json`` and the sync skips recorded names;
``restore_builtin`` clears the record and reinstalls the packaged copy.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kiro_crew import skills as skills_mod
from kiro_crew import skills_uninstalled
from kiro_crew.dashboard.handlers import prompts
from kiro_crew.skills import _PROVENANCE_MARKER, SkillsLoader, _ensure_builtin_skills


def _make_skill(root: Path, name: str, body: str) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {body}\n---\n{body}\n", encoding="utf-8"
    )
    return skill_dir


@pytest.fixture()
def builtin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake packaged-builtin root, also answering as the packaged-name set."""
    root = tmp_path / "packaged-builtins"
    root.mkdir()
    _make_skill(root, "shipped-a", "shipped A")
    _make_skill(root, "shipped-b", "shipped B")
    monkeypatch.setattr(skills_mod, "_BUILTIN_SKILLS_DIR", root)
    monkeypatch.setattr(skills_mod, "_project_skills_dir", lambda: None)
    monkeypatch.setattr(
        skills_mod, "_packaged_skill_names", lambda: frozenset({"shipped-a", "shipped-b"})
    )
    return root


def _loader(base: Path) -> SkillsLoader:
    """A loader over *base* after one explicit sync, as a gateway start leaves it.

    The constructor's own sync is skipped on a running event loop, which the
    test harness provides, so the sync is run here directly.
    """
    _ensure_builtin_skills(base)
    return SkillsLoader(skills_path=base, install_builtins=False)


@pytest.fixture()
def base(tmp_path: Path) -> Path:
    dest = tmp_path / "skills"
    dest.mkdir()
    return dest


def test_a_deleted_shipped_skill_is_not_reinstalled_by_the_next_sync(
    builtin_root: Path, base: Path
) -> None:
    loader = _loader(base)
    assert (base / "shipped-a" / "SKILL.md").is_file()

    assert loader.delete_skill("shipped-a")
    _ensure_builtin_skills(base)

    assert not (base / "shipped-a").exists()
    assert (base / "shipped-b" / "SKILL.md").is_file()
    assert loader.uninstalled_builtins() == ["shipped-a"]


def test_restore_reinstalls_the_packaged_copy_with_provenance(
    builtin_root: Path, base: Path
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")

    assert loader.restore_builtin("shipped-a")

    assert (base / "shipped-a" / "SKILL.md").read_text(encoding="utf-8").endswith("shipped A\n")
    assert (base / "shipped-a" / _PROVENANCE_MARKER).is_file()
    assert loader.uninstalled_builtins() == []
    _ensure_builtin_skills(base)
    assert (base / "shipped-a" / "SKILL.md").is_file()


def test_restore_leaves_an_unrelated_edited_skill_with_an_update_due_alone(
    builtin_root: Path, base: Path
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")
    # The user edits the installed shipped-b, then the package updates it:
    # a full sync would now set the edited copy aside as a user backup.
    edited = base / "shipped-b" / "SKILL.md"
    edited.write_text("---\nname: shipped-b\ndescription: mine\n---\nmy edit\n", encoding="utf-8")
    packaged = builtin_root / "shipped-b" / "SKILL.md"
    packaged.write_text(
        "---\nname: shipped-b\ndescription: shipped B v2\n---\nshipped B v2\n", encoding="utf-8"
    )
    later = edited.stat().st_mtime + 10
    os.utime(packaged, (later, later))

    assert loader.restore_builtin("shipped-a")

    assert (base / "shipped-a" / "SKILL.md").is_file()
    assert edited.read_text(encoding="utf-8").endswith("my edit\n")
    assert sorted(p.name for p in base.iterdir() if "user-backup" in p.name) == []


def test_restore_refuses_a_name_that_was_never_uninstalled(builtin_root: Path, base: Path) -> None:
    loader = _loader(base)
    assert not loader.restore_builtin("shipped-a")
    assert not loader.restore_builtin("not-shipped")


def test_deleting_a_user_skill_leaves_no_record(builtin_root: Path, base: Path) -> None:
    loader = _loader(base)
    _make_skill(base, "mine", "my own")

    assert loader.delete_skill("mine")

    assert skills_uninstalled.read_uninstalled(base) == frozenset()
    assert not (base / skills_uninstalled.UNINSTALLED_RECORD).exists()


def test_a_failed_delete_records_nothing(builtin_root: Path, base: Path) -> None:
    loader = _loader(base)
    assert not loader.delete_skill("shipped-missing")
    assert skills_uninstalled.read_uninstalled(base) == frozenset()


def test_a_failed_delete_of_a_shipped_skill_records_nothing(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    monkeypatch.setattr(skills_mod, "rmtree_force", lambda *_a, **_k: False)

    with pytest.raises(OSError):
        loader.delete_skill("shipped-a")

    assert skills_uninstalled.read_uninstalled(base) == frozenset()


def test_the_record_is_not_discovered_as_a_skill(builtin_root: Path, base: Path) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")
    names = {s["key"] if "key" in s else s["name"] for s in loader.list_skills()}
    assert "shipped-a" not in names
    assert not any(n.startswith(".uninstalled") for n in names)


@pytest.mark.parametrize("content", ["not json", '{"a": 1}', '[1, "", null]'])
def test_a_damaged_record_fails_open_to_the_shipped_default(
    builtin_root: Path, base: Path, content: str
) -> None:
    (base / skills_uninstalled.UNINSTALLED_RECORD).write_text(content, encoding="utf-8")
    _ensure_builtin_skills(base)
    assert (base / "shipped-a" / "SKILL.md").is_file()
    assert (base / "shipped-b" / "SKILL.md").is_file()


def test_a_non_utf8_record_fails_open_instead_of_raising(builtin_root: Path, base: Path) -> None:
    (base / skills_uninstalled.UNINSTALLED_RECORD).write_bytes('["shipped-a"]'.encode("utf-16"))
    assert skills_uninstalled.read_uninstalled(base) == frozenset()
    _ensure_builtin_skills(base)
    assert (base / "shipped-a" / "SKILL.md").is_file()


def test_uninstalled_list_hides_names_the_package_no_longer_ships(
    builtin_root: Path, base: Path
) -> None:
    loader = _loader(base)
    skills_uninstalled.mark_uninstalled(base, "retired-long-ago")
    loader.delete_skill("shipped-b")
    assert loader.uninstalled_builtins() == ["shipped-b"]


def test_deploy_skill_install_honors_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import deploy

    src = tmp_path / "deploy-src"
    _make_skill(src, "deploy-x", "deploy X")
    _make_skill(src, "deploy-y", "deploy Y")
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setattr(deploy, "_SKILLS_DIR", src)
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    skills_uninstalled.mark_uninstalled(home / "skills", "deploy-x")

    deploy._register_core_skills()

    assert not (home / "skills" / "deploy-x").exists()
    assert (home / "skills" / "deploy-y" / "SKILL.md").is_file()


def test_deploy_skill_install_limited_to_one_name_leaves_the_others_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import deploy

    src = tmp_path / "deploy-src"
    _make_skill(src, "deploy-x", "deploy X")
    _make_skill(src, "deploy-y", "deploy Y")
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setattr(deploy, "_SKILLS_DIR", src)
    monkeypatch.setattr(deploy, "config_dir", lambda: home)

    deploy._register_core_skills(only="deploy-x")

    assert (home / "skills" / "deploy-x" / "SKILL.md").is_file()
    assert not (home / "skills" / "deploy-y").exists()


def test_a_failed_restore_keeps_the_skill_listed_as_uninstalled(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")

    def _boom(_dir: Path, only: str | None = None) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(skills_mod, "_ensure_builtin_skills", _boom)
    with pytest.raises(OSError):
        loader.restore_builtin("shipped-a")

    assert loader.uninstalled_builtins() == ["shipped-a"]


def test_a_restore_failing_mid_copy_leaves_no_partial_tree_and_a_retry_is_clean(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")
    real_sync = skills_mod._ensure_builtin_skills

    def _partial_copy(dest_root: Path, only: str | None = None) -> None:
        partial = dest_root / "shipped-a"
        partial.mkdir()
        (partial / "SKILL.md").write_text("truncat", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(skills_mod, "_ensure_builtin_skills", _partial_copy)
    with pytest.raises(OSError):
        loader.restore_builtin("shipped-a")

    assert not (base / "shipped-a").exists()
    assert loader.uninstalled_builtins() == ["shipped-a"]

    monkeypatch.setattr(skills_mod, "_ensure_builtin_skills", real_sync)
    assert loader.restore_builtin("shipped-a")
    assert (base / "shipped-a" / "SKILL.md").read_text(encoding="utf-8").endswith("shipped A\n")
    assert (base / "shipped-a" / _PROVENANCE_MARKER).is_file()


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="POSIX directory modes; root ignores them",
)
def test_a_restore_failing_mid_copy_of_a_read_only_package_leaves_no_partial_tree(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")

    def _partial_read_only_copy(dest_root: Path, only: str | None = None) -> None:
        # copytree carries a 0555 package directory's mode onto the copy.
        scripts = dest_root / "shipped-a" / "scripts"
        scripts.mkdir(parents=True)
        (dest_root / "shipped-a" / "SKILL.md").write_text("truncat", encoding="utf-8")
        (scripts / "run.py").write_text("print()", encoding="utf-8")
        scripts.chmod(0o555)
        raise OSError("disk full")

    monkeypatch.setattr(skills_mod, "_ensure_builtin_skills", _partial_read_only_copy)
    try:
        with pytest.raises(OSError):
            loader.restore_builtin("shipped-a")
        assert not (base / "shipped-a").exists()
    finally:
        if (base / "shipped-a" / "scripts").exists():
            (base / "shipped-a" / "scripts").chmod(0o755)
    assert loader.uninstalled_builtins() == ["shipped-a"]


def test_a_failed_restore_keeps_a_tree_it_did_not_create(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")
    _make_skill(base, "shipped-a", "the user's own")

    def _boom(_dir: Path, only: str | None = None) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(skills_mod, "_ensure_builtin_skills", _boom)
    with pytest.raises(OSError):
        loader.restore_builtin("shipped-a")

    assert (
        (base / "shipped-a" / "SKILL.md").read_text(encoding="utf-8").endswith("the user's own\n")
    )


def test_a_restore_whose_sync_installs_nothing_fails_and_stays_listed(
    builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")
    # The builtin sync logs a failed copy and returns instead of raising.
    monkeypatch.setattr(skills_mod, "_ensure_builtin_skills", lambda _dir, only=None: [])

    with pytest.raises(OSError):
        loader.restore_builtin("shipped-a")

    assert not (base / "shipped-a").exists()
    assert loader.uninstalled_builtins() == ["shipped-a"]


def test_restore_reinstalls_only_the_named_deploy_skill_into_the_home_skills_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import deploy

    src = tmp_path / "deploy-src"
    _make_skill(src, "deploy-x", "deploy X")
    _make_skill(src, "deploy-y", "deploy Y")
    home = tmp_path / "home"
    base = home / "skills"
    base.mkdir(parents=True)
    monkeypatch.setattr(deploy, "_SKILLS_DIR", src)
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    monkeypatch.setattr(skills_mod, "config_dir", lambda: home)
    monkeypatch.setattr(skills_mod, "_BUILTIN_SKILLS_DIR", tmp_path / "no-builtins")
    monkeypatch.setattr(skills_mod, "_project_skills_dir", lambda: None)
    monkeypatch.setattr(
        skills_mod, "_packaged_skill_names", lambda: frozenset({"deploy-x", "deploy-y"})
    )
    loader = SkillsLoader(skills_path=base, install_builtins=False)
    skills_uninstalled.mark_uninstalled(base, "deploy-x")

    assert loader.restore_builtin("deploy-x")

    assert (base / "deploy-x" / "SKILL.md").read_text(encoding="utf-8").endswith("deploy X\n")
    assert not (base / "deploy-y").exists()
    assert loader.uninstalled_builtins() == []


class _Request:
    """Owner-identity request stand-in with a JSON body (see test_skill_write_guard)."""

    def __init__(self, state, body=None):
        self._identity = {"user": "owner"}
        self.app = {"state": state}
        self.method = "POST"
        self.match_info = {}
        self.json = AsyncMock(return_value=body if body is not None else {})

    def get(self, key, default=None):
        return self._identity.get(key, default)

    def __contains__(self, key):
        return key in self._identity

    def __getitem__(self, key):
        return self._identity[key]


@pytest.fixture()
def owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompts, "is_owner_dashboard_request", lambda _r: True, raising=False)
    monkeypatch.setattr(prompts, "_sel", lambda: Mock())


def _state(loader: SkillsLoader) -> SimpleNamespace:
    return SimpleNamespace(context_builder=SimpleNamespace(skills=loader))


@pytest.mark.asyncio
async def test_a_delete_whose_record_write_fails_answers_a_coded_error(
    builtin_root: Path, base: Path, owner: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = _loader(base)

    def _fail(_dir: Path, _name: str) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(skills_mod, "mark_uninstalled", _fail)
    request = _Request(_state(loader))
    request.method = "DELETE"
    request.match_info = {"name": "shipped-a"}

    response = await prompts.api_skill_detail(request)

    assert response.status == 500
    body = json.loads(response.body)
    assert body["code"] == "skill_uninstall_not_recorded"
    assert "shipped-a" in body["error"]
    assert not (base / "shipped-a").exists()


@pytest.mark.asyncio
async def test_the_endpoints_list_and_restore_an_uninstalled_shipped_skill(
    builtin_root: Path, base: Path, owner: None
) -> None:
    loader = _loader(base)
    loader.delete_skill("shipped-a")
    state = _state(loader)

    listed = await prompts.api_skills_uninstalled(_Request(state))
    assert json.loads(listed.body) == {"uninstalled": ["shipped-a"]}

    restored = await prompts.api_skill_restore_builtin(_Request(state, {"name": "shipped-a"}))
    assert restored.status == 200
    assert (base / "shipped-a" / "SKILL.md").is_file()

    again = await prompts.api_skill_restore_builtin(_Request(state, {"name": "shipped-a"}))
    assert again.status == 404
    assert json.loads(again.body)["code"] == "not_uninstalled"


@pytest.mark.asyncio
async def test_restore_requires_a_name(builtin_root: Path, base: Path, owner: None) -> None:
    response = await prompts.api_skill_restore_builtin(_Request(_state(_loader(base)), {}))
    assert response.status == 400
    assert json.loads(response.body)["code"] == "name_required"
