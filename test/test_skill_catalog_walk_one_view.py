"""One skill catalog walk reads the sensitive-path anchors once, and each name once.

A Bot's capability read walks the whole skill catalog. Every entry and every
``SKILL.md`` was decided by the inline gate, and each decision resolved ``$HOME`` and
every override root again; each entry was also resolved from the filesystem root
three times. On a gateway whose other threads hold the GIL, every one of those calls
waits for the GIL again. Pinned here:

* inside one ``walk_decision_roots`` block the inline gate resolves the anchor roots
  once, and again only when a variable they come from changes;
* one walk resolves the roots, and calls ``realpath`` under a skill root, a fixed
  number of times, whatever the number of skills;
* nothing is kept across walks: a crew home repointed between two walks is read by
  the second one.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

from conftest import make_dir_link, requires_symlinks
from kiro_crew import security
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.state import DashboardState

posix_only = pytest.mark.skipif(
    os.sep != "/", reason="elsewhere the walk resolves each name whole, as realpath folds case"
)


@pytest.fixture
def crew_skills(tmp_path, _floor_monkeypatch) -> Path:
    """The crew skill root, the one root the walk keys with no prefix."""
    from kiro_crew.platform.context import current_context

    current_context()
    data_home = tmp_path / "kirocrew_skills"
    data_home.mkdir()
    _floor_monkeypatch.setattr(_shared, "skills_dir", lambda: data_home)
    _floor_monkeypatch.setattr(_shared.Path, "home", lambda: tmp_path)
    # A built target set lives for a minute, so no rebuild lands inside a counted walk,
    # in a cache of this test's own: a later test can get the same tmp_path.
    _floor_monkeypatch.setattr(security.paths, "_home_targets_ttl", lambda *a, **k: 60.0)
    _floor_monkeypatch.setattr(security.paths, "_home_targets_cache", {})
    with patch.object(_shared.KiroCrewConfig, "load", side_effect=FileNotFoundError):
        yield data_home


@pytest.fixture
def root_resolutions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every anchor-root resolution, passed through to the real one."""
    calls: list[str] = []
    real = security.paths._resolve_root_anchors

    def counting(logical_home: str):
        calls.append(logical_home)
        return real(logical_home)

    monkeypatch.setattr(security.paths, "_resolve_root_anchors", counting)
    return calls


def _skills(root: Path, names: list[str]) -> None:
    for name in names:
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")


def _walk() -> dict[str, Path]:
    return _shared.enumerate_skill_catalog(cast(DashboardState, SimpleNamespace(_slots={})))


def test_one_block_resolves_the_anchor_roots_once(tmp_path, crew_skills, root_resolutions):
    paths = [os.path.join(os.path.realpath(tmp_path), f"file-{i}") for i in range(5)]
    security.is_sensitive_resolved_path(paths[0])  # builds the target sets
    root_resolutions.clear()
    outside = [security.is_sensitive_resolved_path(p) for p in paths]
    assert len(root_resolutions) == len(paths)

    root_resolutions.clear()
    with security.walk_decision_roots():
        inside = [security.is_sensitive_resolved_path(p) for p in paths]
        with security.walk_decision_roots():  # an inner block uses the outer one
            inside.append(security.is_sensitive_resolved_path(paths[0]))
    assert len(root_resolutions) == 1
    assert inside == [*outside, outside[0]]

    root_resolutions.clear()
    security.is_sensitive_resolved_path(paths[0])
    assert len(root_resolutions) == 1, "the block keeps nothing once it ends"


def test_a_variable_changed_inside_a_block_resolves_the_roots_again(
    tmp_path, monkeypatch, crew_skills, root_resolutions
):
    kiro_home = tmp_path / "kiro-home"
    (kiro_home / "keys").mkdir(parents=True)
    key_store = os.path.realpath(kiro_home / "keys")
    assert not security.is_sensitive_resolved_path(key_store)
    with monkeypatch.context() as m:
        m.setenv("KIRO_HOME", str(kiro_home))
        assert security.is_sensitive_resolved_path(key_store)
    root_resolutions.clear()
    with security.walk_decision_roots():
        assert not security.is_sensitive_resolved_path(key_store)
        monkeypatch.setenv("KIRO_HOME", str(kiro_home))
        assert security.is_sensitive_resolved_path(key_store)
    assert len(root_resolutions) == 2


def test_a_bounded_decision_in_a_block_resolves_its_own_roots(
    tmp_path, crew_skills, root_resolutions
):
    security.is_sensitive_path(str(tmp_path / "a"))
    root_resolutions.clear()
    with security.walk_decision_roots():
        security.is_sensitive_path(str(tmp_path / "a"))
        security.is_sensitive_path(str(tmp_path / "b"))
    assert len(root_resolutions) == 2


def test_a_crew_home_repointed_between_two_blocks_is_read_by_the_second(
    tmp_path, monkeypatch, crew_skills
):
    crew_a, crew_b = tmp_path / "crew-a", tmp_path / "crew-b"
    for crew in (crew_a, crew_b):
        crew.mkdir()
        (crew / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    link = tmp_path / "crew-link"
    make_dir_link(link, crew_a)
    monkeypatch.setenv("KIROCREW_HOME", str(link))

    with security.walk_decision_roots():
        assert security.is_sensitive_resolved_path(os.path.realpath(crew_a / ".env"))
        assert not security.is_sensitive_resolved_path(os.path.realpath(crew_b / ".env"))
    link.unlink()
    make_dir_link(link, crew_b)
    with security.walk_decision_roots():
        assert security.is_sensitive_resolved_path(os.path.realpath(crew_b / ".env"))


def test_one_walk_resolves_the_roots_as_often_for_three_skills_as_for_thirty(
    crew_skills, root_resolutions
):
    _skills(crew_skills, [f"skill-{i}" for i in range(3)])
    _walk()  # builds the target sets
    root_resolutions.clear()
    assert len(_walk()) == 3
    for_three = len(root_resolutions)

    _skills(crew_skills, [f"skill-{i}" for i in range(3, 20)])
    _skills(crew_skills / "category", [f"nested-{i}" for i in range(10)])
    root_resolutions.clear()
    assert len(_walk()) == 30
    assert len(root_resolutions) == for_three


@posix_only
def test_a_walk_resolves_no_plain_skill_from_the_filesystem_root(crew_skills, monkeypatch):
    _skills(crew_skills, [f"skill-{i}" for i in range(12)])
    _skills(crew_skills / "category", ["one", "two"])
    _walk()
    spellings = (str(crew_skills) + os.sep, os.path.realpath(crew_skills) + os.sep)
    resolved: list[str] = []
    real = os.path.realpath
    walker = threading.get_ident()

    def counting(path, *args, **kwargs):
        if threading.get_ident() == walker:  # this test's walk, not another thread's
            resolved.append(os.fspath(path))
        return real(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os.path, "realpath", counting)
        catalog = _walk()
    assert len(catalog) == 14
    assert [p for p in resolved if p.startswith(spellings)] == []


@requires_symlinks
def test_a_linked_skill_is_still_resolved_whole(tmp_path, crew_skills):
    _skills(crew_skills, ["real"])
    make_dir_link(crew_skills / "alias", crew_skills / "real")
    elsewhere = tmp_path / "elsewhere"
    _skills(elsewhere, ["outside"])
    make_dir_link(crew_skills / "escape", elsewhere / "outside")
    (crew_skills / "linked-file").mkdir()
    (crew_skills / "linked-file" / "SKILL.md").symlink_to(elsewhere / "outside" / "SKILL.md")

    catalog = _walk()

    assert {"real", "alias", "linked-file"} <= set(catalog)
    assert "escape" not in catalog, "a folder linked out of its root stays refused"


@pytest.mark.skipif(os.name != "nt", reason="a directory junction is a Windows reparse point")
def test_a_junction_out_of_a_skill_folder_is_refused_on_windows(tmp_path, crew_skills):
    # os.lstat reports a junction as itself, not as a link, while realpath follows
    # it: the walk resolves every name whole here, so the junction's target is
    # contained, as on main. make_dir_link makes a junction on Windows.
    _skills(crew_skills, ["real"])
    _skills(crew_skills / "category", ["nested"])
    elsewhere = tmp_path / "elsewhere"
    _skills(elsewhere, ["outside", "deeper"])
    make_dir_link(crew_skills / "alias", crew_skills / "real")
    make_dir_link(crew_skills / "escape", elsewhere / "outside")
    make_dir_link(crew_skills / "category" / "escape", elsewhere / "deeper")

    catalog = _walk()

    assert {"real", "alias", "category/nested"} <= set(catalog)
    assert "escape" not in catalog
    assert "category/escape" not in catalog


@requires_symlinks
def test_a_crew_home_repointed_between_two_walks_is_read_by_the_second(
    tmp_path, monkeypatch, crew_skills
):
    _skills(crew_skills, ["plain", "twin"])
    crew_a, crew_b = tmp_path / "crew-a", tmp_path / "crew-b"
    crew_a.mkdir()
    crew_b.mkdir()
    # Under crew-b the crew home's own .env IS the twin's SKILL.md, so the gate fences it.
    (crew_b / ".env").symlink_to(crew_skills / "twin" / "SKILL.md")
    link = tmp_path / "crew-link"
    make_dir_link(link, crew_a)
    monkeypatch.setenv("KIROCREW_HOME", str(link))

    assert {"plain", "twin"} <= set(_walk())
    link.unlink()
    make_dir_link(link, crew_b)
    second = _walk()
    assert "plain" in second
    assert "twin" not in second
