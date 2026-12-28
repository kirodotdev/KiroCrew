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
