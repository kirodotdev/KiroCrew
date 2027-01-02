"""``skill_glob.matches`` finds what ``glob`` finds, and ends where a link loops."""

from __future__ import annotations

import glob
import os

import pytest

from conftest import requires_symlinks
from kiro_crew.acp import kas_skill_scope, skill_glob
from kiro_crew.acp.kas_user_only_skills import user_only_names


def _skill(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: d\n---\nb\n", encoding="utf-8"
    )


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "t[1]"
    for key in ("top", "a/one", "a/b/two", ".dot/three", "a/.git/four"):
        _skill(root / key)
    _skill(root)
    return root


def _files(found):
    return {os.path.normpath(path) for path in found if os.path.isfile(path)}


@pytest.mark.parametrize(
    "tail",
    [
        "*/SKILL.md",
        "**/SKILL.md",
        "**",
        "**/**/SKILL.md",
        "**/b/**/SKILL.md",
        "*/**/SKILL.md",
        "none/**",
    ],
)
def test_it_finds_what_glob_finds(tree, tail):
    pattern = os.path.join(glob.escape(str(tree)), *tail.split("/"))

    expected = _files(glob.glob(pattern, recursive=True))

    assert _files(match for match, _probe in skill_glob.matches(pattern)) == expected


@requires_symlinks
def test_a_link_that_does_not_loop_is_followed(tree, tmp_path):
    _skill(tmp_path / "elsewhere" / "far")
    (tree / "linked").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    pattern = os.path.join(glob.escape(str(tree)), "**", "SKILL.md")

    assert kas_skill_scope.skill_names([pattern]) == {tree.name, "top", "one", "two", "far"}


@requires_symlinks
def test_every_reader_lists_a_looping_tree_once(tree):
    for i in range(3):  # each loop multiplies the paths ``glob`` lists
        (tree / "a" / f"loop-{i}").symlink_to(tree, target_is_directory=True)
    pattern = os.path.join(glob.escape(str(tree)), "**", "SKILL.md")
    expected = sorted(tree / key / "SKILL.md" for key in ("", "top", "a/one", "a/b/two"))
    asked = []

    class Reach:
        def crew_loads(self, match):
            asked.append(match)
            return True

        def kas_loads(self, _match):
            return False

    for path in expected:
        text = path.read_text(encoding="utf-8").replace(
            "---\nb", "disable-model-invocation: true\n---\nb"
        )
        path.write_text(text, encoding="utf-8")

    assert sorted(kas_skill_scope._matched_files([pattern])) == expected
    assert sorted(kas_skill_scope._skill_files([pattern])[0]) == sorted(map(str, expected))
    user_only_names([pattern], Reach())
    assert sorted(asked) == sorted(str(p) for p in expected if p.parent != tree)
