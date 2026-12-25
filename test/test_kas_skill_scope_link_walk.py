"""The skill-file walk of ``kas_skill_scope`` checks a Windows link before it passes it.

On Windows a link in a skill tree can point at a network share, and a listing or a
stat through it opens an SMB connection that authenticates as the gateway.
``kas_skill_scope._matches`` walks a pattern itself on Windows. It runs the Windows
path check (``kas_skill_scope._admitted``) on the literal prefix and on each link
before it lists or stats anything through it. It probes the vetted target.
``_skill_files`` reads the skill files of a pattern through it when it is called
with ``screen_links``. KAS's own skill scope readers match their patterns with glob.

These tests force that walk on every host through
``kas_skill_scope._SCREENS_WINDOWS_LINKS``. Where a POSIX host cannot give Windows
link metadata, they stand in for the link's target or for the check.
"""

from __future__ import annotations

import glob
import importlib.util
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import pytest
from link_probe_helpers import probes_below

from kiro_crew import hooks, platform_compat
from kiro_crew.acp import kas_skill_scope
from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.agent_sdk import harness_skills
from kiro_crew.testing.links import make_dir_link


def _skill(root: Path, folder: str) -> Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {folder}\ndescription: A skill.\n---\nBody.\n", encoding="utf-8")
    return path


def _read(pattern: str) -> list[str]:
    """The files that ``_skill_files`` finds for *pattern* with the link screen, sorted."""
    return sorted(kas_skill_scope._skill_files([pattern], screen_links=True)[0])


def _windows_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kas_skill_scope, "_SCREENS_WINDOWS_LINKS", True)


def _tree_with_a_link(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A skills folder that holds the skill ``kept`` and a link ``far`` to a folder
    outside it that holds a skill, as the tree, the link and the link's target."""
    tree = tmp_path / "skills"
    _skill(tree, "kept")
    target = _skill(tmp_path / "share", "far").parent
    link = tree / "far"
    make_dir_link(link, target)
    return tree, link, target


def _share_target(monkeypatch: pytest.MonkeyPatch, link: Path) -> None:
    """Makes *link*'s own target read as a network share. ``first_linked_ancestor``
    finds no linked folder above any path, so the real check judges *link* alone."""
    monkeypatch.setattr(platform_compat, "first_linked_ancestor", lambda _path: None)
    real_readlink = os.readlink
    monkeypatch.setattr(
        os,
        "readlink",
        lambda path, *a, **k: (
            r"\\evil-host\share" if os.fspath(path) == str(link) else real_readlink(path, *a, **k)
        ),
    )


def test_a_share_prefix_is_refused_before_anything_runs_below_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real check runs on a pattern whose literal prefix is a network share. The
    walk finds nothing, and nothing lists or stats the share or a path below it."""
    share = Path(os.sep * 2 + "evil-host" + os.sep + "share")
    _windows_walk(monkeypatch)
    probes = probes_below(monkeypatch, share)
    pattern = os.path.join(str(share).rstrip(os.sep), "skills", "*", "SKILL.md")
    assert list(kas_skill_scope._matches(pattern)) == []
    assert probes == []


def test_the_drive_and_root_of_a_pattern_count_as_literal() -> None:
    """The ``?`` of an extended-length drive is not a wildcard, as glob reads it. The
    walk starts at the folder that the pattern names."""
    extended = PureWindowsPath(r"\\?\C:\Users\me\skills\*\SKILL.md")
    assert kas_skill_scope._literal_count(extended) == 4
    assert kas_skill_scope._literal_count(PurePosixPath("/home/me/skills/*/SKILL.md")) == 4
    assert kas_skill_scope._literal_count(PurePosixPath("skills/*/SKILL.md")) == 1


def test_the_check_folds_an_extended_length_local_path_and_refuses_a_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check folds the extended-length spelling of a local folder before its
    gates run. It refuses a share in that spelling and a path that the OS cannot
    represent. Only the link screen is stood in for."""
    monkeypatch.setattr(hooks, "_screen_windows_links", lambda target, *a, **k: target)
    folded = kas_skill_scope._admitted(r"\\?\C:\Users\me\skills")
    assert folded is not None
    assert folded.endswith(r"C:\Users\me\skills") and "\\\\?\\" not in folded
    assert kas_skill_scope._admitted(r"\\?\UNC\evil-host\share\skills") is None
    assert kas_skill_scope._admitted("C:\\Users\\me\x00skills") is None


def test_a_relative_path_whose_absolute_form_is_a_share_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check runs the share gate again on the absolute form of the path. A
    relative path is refused when the folder it is relative to is a share."""
    share = os.sep * 2 + "evil-host" + os.sep + "share"
    real_abspath = os.path.abspath
    monkeypatch.setattr(
        os.path,
        "abspath",
        lambda path: os.path.join(share, path) if path == "skills" else real_abspath(path),
    )
    monkeypatch.setattr(hooks, "_screen_windows_links", lambda target, *a, **k: target)
    assert kas_skill_scope._admitted("skills") is None


def test_a_literal_part_that_is_a_refused_link_is_not_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real check also runs on a link that a literal part of the pattern names
    after a wildcard part. A link whose target is a share is left out, and nothing
    lists or stats through it."""
    tree = tmp_path / "skills"
    target = _skill(tmp_path / "share", "far").parent
    link = tree / "a" / "far"
    link.parent.mkdir(parents=True)
    make_dir_link(link, target)
    _windows_walk(monkeypatch)
    _share_target(monkeypatch, link)
    probes = probes_below(monkeypatch, link)
    assert _read(str(tree / "*" / "far" / "SKILL.md")) == []
    assert probes == []


def test_an_entry_whose_link_check_fails_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry whose link check raises ``OSError`` is left out, and the walk goes on
    to the other entries of its folder."""
    tree = tmp_path / "skills"
    for folder in ("broken", "kept"):
        _skill(tree, folder)
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    real = kas_skill_scope._is_link_entry

    def checked(entry: os.DirEntry[str]) -> bool:
        if entry.name == "broken":
            raise OSError("the entry cannot be read")
        return real(entry)

    monkeypatch.setattr(kas_skill_scope, "_is_link_entry", checked)
    found = [match for match, _probe in kas_skill_scope._matches(f"{tree}/*/SKILL.md")]
    assert found == [str(tree / "kept" / "SKILL.md")]


def test_a_wildcard_last_part_asks_no_link_whether_it_leads_to_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wildcard last part matches a link to a file or to a folder. The walk runs no
    folder check on the link's target."""
    tree, link, _target = _tree_with_a_link(tmp_path)
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    checked: list[str] = []
    real_isdir = os.path.isdir

    def isdir(path: Any) -> bool:
        if os.fspath(path) == str(link):
            checked.append(os.fspath(path))
        return real_isdir(path)

    monkeypatch.setattr(os.path, "isdir", isdir)
    found = sorted(match for match, _probe in kas_skill_scope._matches(f"{tree}/*"))
    assert found == [str(link), str(tree / "kept")]
    assert checked == []


def test_a_link_to_a_share_is_refused_before_anything_runs_through_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real check runs, and only the link's own target is stood in for. A link
    whose target is a UNC share is left out, and nothing lists or stats through it."""
    tree, link, _target = _tree_with_a_link(tmp_path)
    _windows_walk(monkeypatch)
    _share_target(monkeypatch, link)
    probes = probes_below(monkeypatch, link)

    assert _read(str(tree / "*" / "SKILL.md")) == [str(tree / "kept" / "SKILL.md")]
    assert probes == []


def test_an_admitted_link_is_probed_by_its_vetted_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link the check admits keeps its match, which is spelled through the link.
    The file check runs on the target the check gave."""
    tree, link, target = _tree_with_a_link(tmp_path)
    _windows_walk(monkeypatch)
    monkeypatch.setattr(
        kas_skill_scope,
        "_admitted",
        lambda path: str(target) if path == str(link) else path,
    )
    checked: list[str] = []
    real_isfile = os.path.isfile

    def isfile(path: Any) -> bool:
        checked.append(os.fspath(path))
        return real_isfile(path)

    monkeypatch.setattr(os.path, "isfile", isfile)
    found = _read(str(tree / "*" / "SKILL.md"))
    assert found == [str(link / "SKILL.md"), str(tree / "kept" / "SKILL.md")]
    assert str(target / "SKILL.md") in checked
    assert str(link / "SKILL.md") not in checked


def test_a_literal_prefix_the_check_refuses_is_not_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "skills"
    _skill(tree, "kept")
    _windows_walk(monkeypatch)
    monkeypatch.setattr(
        kas_skill_scope,
        "_admitted",
        lambda path: None if path == str(tree) else path,
    )
    probes = probes_below(monkeypatch, tree)
    pattern = str(tree / "*" / "SKILL.md")
    assert kas_skill_scope._skill_files([pattern], screen_links=True) == ({}, True)
    assert probes == []


def test_the_windows_walk_matches_what_glob_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every link admitted as it is, the walk finds what ``glob.iglob`` without
    ``recursive`` finds for each kind of pattern part. That call reads a ``**`` part
    as ``*``."""
    tree = tmp_path / "tree[1]"
    for folder in ("a", "b", "a/x", "a/x/y", ".hidden", "b/.dot", "c"):
        _skill(tree, folder)
    (tree / "a" / "notes.md").write_text("notes\n", encoding="utf-8")
    make_dir_link(tree / "linked", tree / "a")
    root = glob.escape(str(tree))
    patterns = [
        f"{root}/*/SKILL.md",
        f"{root}/**/SKILL.md",
        f"{root}/a/*",
        f"{root}/.h*/SKILL.md",
        f"{root}/[ab]/SKILL.md",
        f"{root}/*/*/SKILL.md",
        f"{root}/a/x/SKILL.md",
        f"{root}/missing/*/SKILL.md",
        glob.escape(str(tree / "c" / "SKILL.md")),
    ]
    expected = {pattern: sorted(glob.glob(pattern)) for pattern in patterns}
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    walked = {
        pattern: sorted({match for match, _probe in kas_skill_scope._matches(pattern)})
        for pattern in patterns
    }
    assert walked == expected
    assert all(walked[pattern] for pattern in patterns if "missing" not in pattern)


@pytest.mark.parametrize("unrepresentable", ["\x00", "\ud800"], ids=["nul", "lone-surrogate"])
def test_a_literal_part_the_os_cannot_represent_matches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unrepresentable: str
) -> None:
    """A literal part that holds a character the OS cannot represent matches nothing
    when a wildcard comes before it, as in glob. The walk raises no error. Windows
    can represent a lone surrogate, so on Windows that part names a missing folder."""
    tree = tmp_path / "skills"
    _skill(tree, "kept")
    pattern = os.path.join(glob.escape(str(tree)), "*", f"a{unrepresentable}b", "*", "SKILL.md")
    assert glob.glob(pattern) == []
    _windows_walk(monkeypatch)
    assert list(kas_skill_scope._matches(pattern)) == []


def test_a_literal_part_that_names_nothing_gets_no_link_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A literal part that names no entry ends its branch after one existence check, as
    in glob. Only a literal part that exists gets the link test."""
    tree = tmp_path / "skills"
    for name in ("one", "two", "three"):
        (tree / name).mkdir(parents=True)
    kept = _skill(tree, "kept")
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    tested: list[str] = []
    real = platform_compat.is_link_or_junction

    def is_link_or_junction(path: Any) -> bool:
        tested.append(os.fspath(path))
        return real(path)

    monkeypatch.setattr(platform_compat, "is_link_or_junction", is_link_or_junction)
    found = [match for match, _probe in kas_skill_scope._matches(f"{tree}/*/SKILL.md")]
    assert found == [str(kept)]
    assert tested == [str(kept)]


@pytest.mark.parametrize(
    "reader",
    [
        "skill_names",
        "default_tree_skill_names",
        "allowed_default_tree_skills",
        "matched_files",
        "self_loaded_skill_names",
    ],
)
def test_kas_own_readers_match_with_glob_where_the_windows_walk_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    """KAS's own skill scope readers match each pattern with glob, also where the
    Windows walk runs. A skill behind a link that the walk's check refuses stays in
    what they read."""
    tree, link, _target = _tree_with_a_link(tmp_path)
    pattern = str(tree / "*" / "SKILL.md")
    _windows_walk(monkeypatch)
    monkeypatch.setattr(
        kas_skill_scope, "_admitted", lambda path: None if path == str(link) else path
    )
    monkeypatch.setattr(kas_skill_scope, "_default_tree_globs", lambda work_dir, **_: [pattern])
    both = {"far", "kept"}
    if reader == "skill_names":
        assert kas_skill_scope.skill_names([pattern]) == both
    elif reader == "default_tree_skill_names":
        assert kas_skill_scope.default_tree_skill_names(None) == both
    elif reader == "allowed_default_tree_skills":
        allow = {"capability": "skill", "effect": "allow", "match": ["far"]}
        spec = {"permissions": {"rules": [allow]}}
        found = kas_skill_scope._allowed_default_tree_skills(spec, None)
        assert found == [glob.escape(str(link / "SKILL.md"))]
    elif reader == "matched_files":
        found_files = kas_skill_scope._matched_files([pattern])
        assert found_files == [link / "SKILL.md", tree / "kept" / "SKILL.md"]
    else:
        spec = {"resources": [f"skill://{pattern}"]}
        names = harness_skills.self_loaded_skill_names(
            PROVIDER_LABEL_KAS, "mapped", spec, agents_dir=tmp_path / "agents", work_dir=None
        )
        assert names == both


@pytest.mark.skipif(
    importlib.util.find_spec("_winapi") is None, reason="directory junctions are Windows-only"
)
def test_a_skill_below_a_real_local_junction_is_found(tmp_path: Path) -> None:
    """No stand-ins: a junction made with ``_winapi.CreateJunction`` to a local folder."""
    import _winapi

    tree = tmp_path / "skills"
    tree.mkdir()
    target = _skill(tmp_path / "elsewhere", "far").parent
    getattr(_winapi, "CreateJunction")(str(target), str(tree / "far"))
    pattern = str(tree / "*" / "SKILL.md")
    names, complete = kas_skill_scope._skill_files([pattern], screen_links=True)
    assert complete is True
    assert names == {str(tree / "far" / "SKILL.md"): "far"}
