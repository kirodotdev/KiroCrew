"""A symlink a WSL process makes on /mnt/c is an LX reparse point Windows cannot follow."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from app_manager_helpers import _make_app_source, app_home_fixture  # noqa: F401 - fixture

from kiro_crew import platform_compat, platform_compat_links
from kiro_crew.apps import bridges
from kiro_crew.apps.bridges_sources import _skills_dir
from kiro_crew.apps.manager import app_dir, install_app
from kiro_crew.apps.manifest import AppManifest

_IO_REPARSE_TAG_LX_SYMLINK = 0xA000001D
_IO_REPARSE_TAG_CLOUD = 0x9000701A  # a placeholder: holds its own data, not a link


def _lstat_with_tag(tag: int):
    return SimpleNamespace(st_mode=stat.S_IFREG | 0o666, st_reparse_tag=tag)


@pytest.mark.parametrize(
    "tag, expected",
    [(_IO_REPARSE_TAG_LX_SYMLINK, True), (_IO_REPARSE_TAG_CLOUD, False), (0, False)],
)
def test_one_lstat_reads_an_lx_link_as_a_link(monkeypatch, tag, expected):
    monkeypatch.setattr(os, "lstat", lambda _p: _lstat_with_tag(tag))
    assert platform_compat_links._one_lstat_link_or_junction("x") is expected


def test_registration_tests_the_link_before_exists_raises(tmp_path, app_home, monkeypatch):
    src = _make_app_source(tmp_path, name="tapp", skills=["skills/sk1"])
    (src / "skills" / "sk1").mkdir(parents=True)
    (src / "skills" / "sk1" / "SKILL.md").write_text("---\nname: sk1\n---\n")
    assert install_app(src).ok
    manifest = AppManifest.from_json_file(app_dir("tapp") / "app.json")
    stale = _skills_dir() / "tapp" / "sk1"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("stand-in for an LX link")

    real_exists = Path.exists
    real_is_link = platform_compat.is_link_or_junction

    def exists(self, *a, **k):
        if self == stale:
            raise OSError(1920, "The file cannot be accessed by the system")
        return real_exists(self, *a, **k)

    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(
        platform_compat, "is_link_or_junction", lambda p: Path(p) == stale or real_is_link(p)
    )

    assert bridges._register_skills("tapp", manifest, app_dir("tapp")) == ["tapp/sk1"]
    assert os.path.realpath(stale) == os.path.realpath(app_dir("tapp") / "skills" / "sk1")


def _stand_in_lx_links(monkeypatch, *paths: Path) -> None:
    """Make *paths* read as links whose target Windows cannot read, as a WSL LX link does."""
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stand-in for an LX link")
    real_is_link = platform_compat.is_link_or_junction
    real_readlink = os.readlink

    def readlink(p, *a, **k):
        if Path(p) in paths:
            raise ValueError("not a symbolic link")
        return real_readlink(p, *a, **k)

    monkeypatch.setattr(
        platform_compat, "is_link_or_junction", lambda p: Path(p) in paths or real_is_link(p)
    )
    monkeypatch.setattr(os, "readlink", readlink)


def test_deregister_keeps_a_link_whose_target_cannot_be_read(app_home, monkeypatch):
    namespaced = _skills_dir() / "tapp" / "old"
    flat = _skills_dir() / "old"
    _stand_in_lx_links(monkeypatch, namespaced, flat)

    bridges._deregister_skills("tapp")

    assert namespaced.is_file() and flat.is_file()


def test_reconcile_keeps_a_stale_link_whose_target_cannot_be_read(tmp_path, app_home, monkeypatch):
    src = _make_app_source(tmp_path, name="tapp", skills=["skills/sk1"])
    (src / "skills" / "sk1").mkdir(parents=True)
    (src / "skills" / "sk1" / "SKILL.md").write_text("---\nname: sk1\n---\n")
    assert install_app(src).ok
    namespaced = _skills_dir() / "tapp" / "old"
    flat = _skills_dir() / "old"
    _stand_in_lx_links(monkeypatch, namespaced, flat)

    bridges.reconcile_app_skills("tapp", relink=False)

    assert namespaced.is_file() and flat.is_file()


def test_deregister_removes_a_readable_link_when_only_its_flat_link_is_unreadable(
    tmp_path, app_home, monkeypatch
):
    """Deregistration is the revoke path: a link this OS can follow must not survive it."""
    skill = tmp_path / "skill"
    skill.mkdir()
    namespaced = _skills_dir() / "tapp" / "old"
    namespaced.parent.mkdir(parents=True, exist_ok=True)
    platform_compat.symlink_or_junction(str(skill), str(namespaced))
    flat = _skills_dir() / "old"
    _stand_in_lx_links(monkeypatch, flat)

    assert bridges._deregister_skills("tapp") == 1

    assert not platform_compat.is_link_or_junction(namespaced) and not namespaced.exists()
    assert flat.is_file()


def test_the_leaf_screen_refuses_a_link_whose_target_cannot_be_read(monkeypatch):
    from kiro_crew import hooks

    leaf = os.path.join("C:\\", "Users", "u", "skills", "lx")
    monkeypatch.setattr(platform_compat, "first_linked_ancestor", lambda _p: None)
    monkeypatch.setattr(platform_compat, "is_link_or_junction", lambda p: str(p) == leaf)

    def readlink(_p, *a, **k):
        raise ValueError("not a symbolic link")

    monkeypatch.setattr(os, "readlink", readlink)

    errors: list[OSError] = []
    assert hooks._screen_windows_links(leaf, errors) is None
    assert errors == []


def test_the_builtin_fingerprint_reads_an_unreadable_link_as_unreadable(tmp_path, monkeypatch):
    from kiro_crew import skills, skills_builtin_provenance

    (tmp_path / "lx").mkdir()
    real_is_link = skills.is_link_or_junction
    # Patched through the skills facade, which mirrors the name to every holder.
    monkeypatch.setattr(
        skills,
        "is_link_or_junction",
        lambda p: Path(p).name == "lx" or real_is_link(p),
    )

    def readlink(_p, *a, **k):
        raise ValueError("not a symbolic link")

    monkeypatch.setattr(os, "readlink", readlink)

    assert ("lx", "unreadable", "") in list(skills_builtin_provenance._tree_entries(tmp_path))
