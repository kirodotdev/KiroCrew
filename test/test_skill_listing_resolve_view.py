"""One ``GET /api/skills`` build resolves each folder once, and keeps nothing after it.

``collect_skills_blocking`` resolves thousands of paths that share a few folders. On a
host whose home sits under a link every resolve walks that link again, and in a busy
gateway each ``lstat`` waits for the GIL. The build now opens a resolve view
(``one_listing_view``) that answers ``Path.resolve`` from its parent's answer.

Pinned here:
- the view answers exactly what ``Path.resolve`` answers, strict or not, on links,
  chains, loops, dangling links, missing folders and files used as folders;
- a build reads a linked folder once, not once per row under it;
- nothing outlives the build: a link re-pointed between two builds is read again by
  the next one. ``test_a_repointed_link_changes_the_next_builds_agent_credit`` is the
  build-level proof; it fails when the view is kept across builds. The install, edit
  and remove tests guard the loader's own rows, which do not go through the view.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from skill_browser_helpers import (  # noqa: F401 -- the fixture is requested by name
    _write_skill,
    fake_home_fixture,
)

from kiro_crew.dashboard.handlers import _shared as shared
from kiro_crew.dashboard.handlers._shared import (
    collect_skills_blocking,
    listing_resolve,
    one_listing_view,
)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX link layout")


def _outcome(fn):
    try:
        return ("ok", str(fn()))
    except (OSError, RuntimeError) as exc:
        return ("raised", type(exc))


def _tree(tmp_path: Path) -> tuple[Path, list[Path]]:
    real = tmp_path / "real"
    (real / "a" / "b").mkdir(parents=True)
    (real / "a" / "b" / "SKILL.md").write_text("x")
    (real / "file.txt").write_text("x")
    other = tmp_path / "other"
    (other / "c").mkdir(parents=True)
    (other / "c" / "SKILL.md").write_text("x")
    home = tmp_path / "home"
    home.symlink_to(real)
    (real / "to-other").symlink_to(other)
    (real / "relative").symlink_to("a/b")
    (real / "updir").symlink_to("../other/c")
    (real / "chain").symlink_to(real / "to-other")
    (real / "dangling").symlink_to(tmp_path / "nowhere")
    (real / "loop").symlink_to(real / "loop")
    (real / "a" / "leaf-link.md").symlink_to(real / "a" / "b" / "SKILL.md")
    # A folder its owner may list but not enter: every lookup under it fails EACCES.
    (real / "locked" / "in").mkdir(parents=True)
    (real / "locked").chmod(0o600)
    names = [
        "",
        "a",
        "a/b",
        "a/b/SKILL.md",
        "a/leaf-link.md",
        "a/missing",
        "a/missing/deeper/SKILL.md",
        "file.txt",
        "file.txt/inside",
        "to-other",
        "to-other/c/SKILL.md",
        "relative/SKILL.md",
        "updir/SKILL.md",
        "chain/c",
        "chain/c/SKILL.md",
        "dangling",
        "dangling/SKILL.md",
        "loop",
        "loop/SKILL.md",
        "a/./b",
        "a/../a/b",
        "locked",
        "locked/in",
        "locked/in/SKILL.md",
    ]
    paths = [home / n if n else home for n in names]
    paths += [real / n if n else real for n in names]
    paths.append(Path(str(home / "a") + "//b"))
    return home, paths


@pytest.fixture
def tree(tmp_path):
    home, paths = _tree(tmp_path)
    yield home, paths
    # Give the locked folder back to its owner, or pytest cannot remove the tree.
    (tmp_path / "real" / "locked").chmod(0o700)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores folder permissions"
)
@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_the_view_answers_what_path_resolve_answers(tree, order):
    _, paths = tree
    if order == "reverse":
        paths = list(reversed(paths))
    with one_listing_view():
        for strict in (False, True):
            for path in paths:
                expected = _outcome(lambda: path.resolve(strict=strict))
                got = _outcome(lambda: listing_resolve(path, strict=strict))
                assert got == expected, (path, strict)
                # A second ask in the same build answers the same.
                assert _outcome(lambda: listing_resolve(path, strict=strict)) == expected


def test_a_folder_created_as_a_link_mid_build_is_resolved_through_its_target(tmp_path):
    """A name missing when first asked is not remembered, so a path under it is canonical."""
    target = tmp_path / "target"
    (target / "s").mkdir(parents=True)
    (target / "s" / "SKILL.md").write_text("x")
    later = tmp_path / "later"
    with one_listing_view():
        assert listing_resolve(later) == later.resolve()
        later.symlink_to(target)
        skill_md = later / "s" / "SKILL.md"
        assert listing_resolve(skill_md) == skill_md.resolve()
        assert listing_resolve(skill_md) == target.resolve() / "s" / "SKILL.md"


def test_a_dangling_link_whose_target_appears_mid_build_is_resolved_through_it(tmp_path):
    """A link whose target is missing is not remembered, so a path under it is canonical."""
    real = tmp_path / "real"
    (real / "s").mkdir(parents=True)
    (real / "s" / "SKILL.md").write_text("x")
    gone = tmp_path / "gone"
    link = tmp_path / "link"
    link.symlink_to(gone)
    with one_listing_view():
        assert listing_resolve(link) == link.resolve()
        gone.symlink_to(real)
        skill_md = link / "s" / "SKILL.md"
        assert listing_resolve(skill_md) == skill_md.resolve()
        assert listing_resolve(skill_md) == real.resolve() / "s" / "SKILL.md"


def test_outside_a_build_it_is_path_resolve(tree, monkeypatch):
    home, _ = tree
    calls = []
    real_resolve = Path.resolve

    def spy(self, strict=False):
        calls.append(str(self))
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", spy)
    target = home / "a" / "b" / "SKILL.md"
    assert listing_resolve(target) == real_resolve(target)
    assert calls == [str(target)]


class _NoLoaderRows:
    def list_skills(self):
        return []

    def catalog_project_skills(self, project_dir):
        return []


def test_a_linked_folder_is_read_once_per_build(fake_home, monkeypatch):
    """Thirty package rows under one linked root read that link once, not thirty times."""
    store = fake_home / "aim-real"
    link = fake_home / "aim"
    link.symlink_to(store)
    package_skills = []
    for i in range(30):
        skill_dir = _write_skill(store / f"pkg{i}" / "skills", "same")
        package_skills.append(
            {
                "key": f"package/pkg{i}/same",
                "name": "same",
                "source": "package",
                "path": str(link / f"pkg{i}" / "skills" / "same" / "SKILL.md"),
            }
        )
        assert skill_dir.is_dir()

    reads = []
    real_lstat = os.lstat

    def counting_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(link):
            reads.append(path)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", counting_lstat)
    rows = collect_skills_blocking(_NoLoaderRows(), [dict(r) for r in package_skills], None)
    monkeypatch.setattr(os, "lstat", real_lstat)

    assert len(reads) <= 2, len(reads)
    # The same rows as a build with every resolve taken whole.
    monkeypatch.setattr(
        shared, "listing_resolve", lambda path, *, strict=False: path.resolve(strict=strict)
    )
    assert collect_skills_blocking(_NoLoaderRows(), [dict(r) for r in package_skills], None) == rows


def test_a_link_repointed_between_builds_resolves_to_its_new_target(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root in (first, second):
        (root / "s").mkdir(parents=True)
        (root / "s" / "SKILL.md").write_text("x")
    link = tmp_path / "skills"
    link.symlink_to(first)
    target = link / "s" / "SKILL.md"
    with one_listing_view():
        assert listing_resolve(target) == first.resolve() / "s" / "SKILL.md"
        link.unlink()
        link.symlink_to(second)
        # Inside one build the first answer holds: one build is one view of the folders.
        assert listing_resolve(target) == first.resolve() / "s" / "SKILL.md"
    with one_listing_view():
        assert listing_resolve(target) == second.resolve() / "s" / "SKILL.md"
    assert listing_resolve(target) == second.resolve() / "s" / "SKILL.md"


def test_a_repointed_link_changes_the_next_builds_agent_credit(fake_home):
    """A package row listed under a link is credited by the folder the link names NOW.

    The agent's glob names the second store's file. While the link names the first
    store the row is not that file; once it is re-pointed, the next build must resolve
    the row again and credit the agent, and pointing it back must take the credit away.
    """
    first = fake_home / "store-first"
    second = fake_home / "store-second"
    for store in (first, second):
        _write_skill(store, "s", description="x")
    link = fake_home / "packages"
    link.symlink_to(first)
    agents_dir = fake_home / ".kiro" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "loader.json").write_text(
        json.dumps(
            {
                "name": "loader",
                "resources": [f"skill://{os.path.realpath(second / 's' / 'SKILL.md')}"],
            }
        )
    )
    row = {
        "key": "package/s",
        "name": "s",
        "source": "package",
        "path": str(link / "s" / "SKILL.md"),
    }

    def credit() -> list[str]:
        rows = collect_skills_blocking(_NoLoaderRows(), [dict(row)], None)
        (listed,) = [r for r in rows if r.get("key") == "package/s"]
        return listed["loaded_by_agents"]

    assert credit() == []
    link.unlink()
    link.symlink_to(second)
    assert credit() == ["loader"]
    link.unlink()
    link.symlink_to(first)
    assert credit() == []


@pytest.fixture
def real_loader(fake_home, close_skills_loaders):
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.skills import SkillsLoader

    return SkillsLoader(
        skills_path=fake_home / ".kiro" / "crew" / "skills",
        install_builtins=False,
        config=KiroCrewConfig(),
    )


def _by_name(rows):
    return {row["name"]: row for row in rows}


_BODY = "---\nname: {name}\ndescription: {description}\n---\nbody\n"


# The loader's own rows do not pass through the view; these pin that a build still
# lists what the loader holds after each change.
def test_an_installed_skill_shows_in_the_next_build(real_loader):
    assert "fresh" not in _by_name(collect_skills_blocking(real_loader, [], None))
    assert real_loader.create_skill("fresh", _BODY.format(name="fresh", description="new one"))
    rows = _by_name(collect_skills_blocking(real_loader, [], None))
    assert rows["fresh"]["description"] == "new one"


def test_an_edited_skill_shows_its_edit_in_the_next_build(real_loader):
    assert real_loader.create_skill("edited", _BODY.format(name="edited", description="before"))
    assert (
        _by_name(collect_skills_blocking(real_loader, [], None))["edited"]["description"]
        == "before"
    )
    assert real_loader.update_skill("edited", _BODY.format(name="edited", description="after"))
    rows = _by_name(collect_skills_blocking(real_loader, [], None))
    assert rows["edited"]["description"] == "after"


def test_a_removed_skill_is_gone_from_the_next_build(real_loader):
    assert real_loader.create_skill("doomed", _BODY.format(name="doomed", description="x"))
    assert "doomed" in _by_name(collect_skills_blocking(real_loader, [], None))
    assert real_loader.delete_skill("doomed")
    assert "doomed" not in _by_name(collect_skills_blocking(real_loader, [], None))


def test_a_kiro_user_skill_written_on_disk_shows_in_the_next_build(fake_home, real_loader):
    """An install by hand, with no loader signal, is read from disk by the next build."""
    user_root = fake_home / ".kiro" / "skills"
    assert "by-hand" not in _by_name(collect_skills_blocking(real_loader, [], None))
    _write_skill(user_root, "by-hand", description="written on disk")
    rows = _by_name(collect_skills_blocking(real_loader, [], None))
    assert rows["by-hand"]["description"] == "written on disk"
