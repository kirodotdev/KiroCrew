"""The skill-file walks of ``kas_skill_scope`` check a Windows link before they pass it.

On Windows a link in a skill tree can point at a network share, and a listing or a
stat through it opens an SMB connection that authenticates as the gateway.
``kas_skill_scope._matches`` walks a pattern itself on Windows. It runs the Windows
path check (``kas_skill_scope._admitted``) on the literal prefix and on each link
before it lists or stats anything through it. It probes the vetted target.
``_skill_files`` and ``_matched_files`` read the skill files of a scope through it.

These tests force that walk on every host through
``kas_skill_scope._SCREENS_WINDOWS_LINKS``. Where a POSIX host cannot give Windows
link metadata, they stand in for the link's target or for the check.
"""

from __future__ import annotations

import glob
import importlib.util
import logging
import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import pytest

from kiro_crew import hooks, platform_compat, platform_compat_links
from kiro_crew.acp import kas_skill_scope
from kiro_crew.testing.links import make_dir_link

_READERS = ("skill_files", "matched_files")


def _skill(root: Path, folder: str) -> Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {folder}\ndescription: A skill.\n---\nBody.\n", encoding="utf-8")
    return path


def _read(reader: str, pattern: str) -> list[str]:
    """The files that the reader *reader* finds for *pattern*, sorted."""
    if reader == "skill_files":
        return sorted(kas_skill_scope._skill_files([pattern])[0])
    return sorted(str(path) for path in kas_skill_scope._matched_files([pattern]))


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The messages that ``kas_skill_scope`` logged, in the order it logged them."""
    return [r.getMessage() for r in caplog.records if r.name == kas_skill_scope.logger.name]


def _stopped(pattern: str, bound: int) -> str:
    """The warning that ``_within_bound`` logs when the walk of *pattern* stops at the
    folder bound *bound*."""
    return (
        f"KAS skill scope: the walk of {pattern} lists more than {bound} folders; "
        "the rest is left out"
    )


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


def _probes_below(monkeypatch: pytest.MonkeyPatch, link: Path) -> list[tuple[str, str]]:
    """A list that collects each listing, stat or lstat that runs through *link*.

    A listing or a stat of the link itself follows it, and so does any call on a
    path below it. An lstat of the link itself reads only the link. Windows spells
    a share root with a final separator. The list drops that separator before it
    compares paths.
    """
    probes: list[tuple[str, str]] = []
    spelled = str(link).rstrip(os.sep)

    def recorded(name: str, real: Callable[..., Any], itself: bool) -> Callable[..., Any]:
        def call(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, os.PathLike)):
                text = os.fspath(path)
                if (itself and text == spelled) or text.startswith(spelled + os.sep):
                    probes.append((name, text))
            return real(path, *args, **kwargs)

        return call

    monkeypatch.setattr(os, "scandir", recorded("scandir", os.scandir, True))
    monkeypatch.setattr(os, "stat", recorded("stat", os.stat, True))
    monkeypatch.setattr(os, "lstat", recorded("lstat", os.lstat, False))
    return probes


def test_a_share_prefix_is_refused_before_anything_runs_below_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real check runs on a pattern whose literal prefix is a network share. The
    walk finds nothing, and nothing lists or stats the share or a path below it."""
    share = Path(os.sep * 2 + "evil-host" + os.sep + "share")
    _windows_walk(monkeypatch)
    probes = _probes_below(monkeypatch, share)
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


@pytest.mark.parametrize("reader", _READERS)
def test_a_literal_part_that_is_a_refused_link_is_not_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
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
    monkeypatch.setattr(platform_compat, "first_linked_ancestor", lambda _path: None)
    real_readlink = os.readlink
    monkeypatch.setattr(
        os,
        "readlink",
        lambda path, *a, **k: (
            r"\\evil-host\share" if os.fspath(path) == str(link) else real_readlink(path, *a, **k)
        ),
    )
    probes = _probes_below(monkeypatch, link)
    assert _read(reader, str(tree / "*" / "far" / "SKILL.md")) == []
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


def test_the_double_star_parts_of_a_pattern_share_one_depth_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``**`` parts of one pattern descend at most ``_MAX_RECURSIVE_DEPTH``
    folders together. A match that needs more folders than that in total is not
    found."""
    tree = tmp_path / "skills"
    _skill(tree, "a/x/c")
    _skill(tree, "a/b/x/c/d")
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_MAX_RECURSIVE_DEPTH", 2)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    found = [match for match, _probe in kas_skill_scope._matches(f"{tree}/**/x/**/SKILL.md")]
    assert found == [str(tree / "a" / "x" / "c" / "SKILL.md")]


def test_a_trailing_double_star_lists_only_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pattern that ends in ``**`` matches each file of a folder without listing the
    file. Only the folders count toward the folder bound."""
    tree = tmp_path / "skills"
    tree.mkdir()
    for i in range(8):
        (tree / f"note-{i}.md").write_text("notes\n", encoding="utf-8")
    _skill(tree, "kept")
    pattern = f"{tree}/**"
    expected = sorted({match.rstrip(os.sep) for match in glob.glob(pattern, recursive=True)})
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 3)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    assert sorted(match for match, _probe in kas_skill_scope._matches(pattern)) == expected


@pytest.mark.parametrize("before", ["kept", "*"])
def test_a_double_star_after_a_file_matches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """A final ``**`` matches the path before it only when that path is a folder, as in
    glob. After a file it matches nothing."""
    tree = tmp_path / "skills"
    _skill(tree, "kept")
    pattern = f"{glob.escape(str(tree))}/{before}/SKILL.md/**"
    assert glob.glob(pattern, recursive=True) == []
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    assert list(kas_skill_scope._matches(pattern)) == []


def _notes_tree(tmp_path: Path) -> Path:
    """A skills folder that holds the skill ``a/b`` and a ``notes.md`` file at its top
    and in ``a``."""
    tree = tmp_path / "skills"
    _skill(tree, "a/b")
    for notes in (tree / "notes.md", tree / "a" / "notes.md"):
        notes.write_text("notes\n", encoding="utf-8")
    return tree


def _windows_dot_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes ``os.path.lexists`` drop a final ``.`` part before it checks a path, as
    Windows does when it opens one."""
    real = os.path.lexists

    def lexists(path: Any) -> bool:
        text = os.fspath(path)
        return real(text[:-2] if text.endswith(("/.", "\\.")) else text)

    monkeypatch.setattr(os.path, "lexists", lexists)


@pytest.mark.parametrize("tail", ["**/", "*/", "**/.", "*/."])
def test_a_wildcard_part_before_a_final_separator_or_dot_matches_folders_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tail: str
) -> None:
    """Before a final separator or ``.`` part, a wildcard part matches folders only, as
    in glob."""
    tree = _notes_tree(tmp_path)
    pattern = f"{glob.escape(str(tree))}/{tail}"
    expected = sorted({os.path.normpath(match) for match in glob.glob(pattern, recursive=True)})
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    assert sorted(match for match, _probe in kas_skill_scope._matches(pattern)) == expected
    assert all(os.path.isdir(match) for match in expected)


@pytest.mark.parametrize("windows_rule", [True, False])
@pytest.mark.parametrize("before", ["notes.md", "*/notes.md", "a"])
def test_a_final_dot_after_a_literal_part_matches_where_glob_finds_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, windows_rule: bool
) -> None:
    """Before a final ``.`` part, a literal part matches where glob finds the path with
    the ``.``. On POSIX only a folder matches. Windows drops a final ``.`` when it opens
    a path, so a file matches there too."""
    tree = _notes_tree(tmp_path)
    if windows_rule:
        _windows_dot_rule(monkeypatch)
    pattern = f"{glob.escape(str(tree))}/{before}/."
    expected = sorted({os.path.normpath(match) for match in glob.glob(pattern, recursive=True)})
    if windows_rule:
        assert expected
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    assert sorted(match for match, _probe in kas_skill_scope._matches(pattern)) == expected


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


@pytest.mark.parametrize("reader", ("ordered", "unordered", "matched_files", "skill_names"))
def test_a_walk_past_the_folder_bound_stops_and_says_so(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reader: str,
) -> None:
    """Two links that lead back to their own folder double the folders a ``**`` walk
    lists at each level. Below those links, the walk of one pattern lists at most
    ``_MAX_SKILL_FILES`` folders. The two folders above them do not count. The walk then
    stops. The read keeps the skill found before the bound and goes on to the next
    pattern. One warning names the pattern that stopped. ``skill_names`` logs a second
    warning, which names the file bound and the folder bound."""
    tree = tmp_path / "skills"
    tree.mkdir()
    (tree / "SKILL.md").write_text(
        "---\nname: root\ndescription: A skill.\n---\nBody.\n", encoding="utf-8"
    )
    loop = tree / "loop"
    loop.mkdir()
    for name in ("one", "two"):
        make_dir_link(loop / name, loop)
    later = _skill(tmp_path / "later", "kept")
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_MAX_RECURSIVE_DEPTH", 10)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 50)
    monkeypatch.setattr(
        kas_skill_scope,
        "_admitted",
        lambda path: str(loop) if Path(path).name in ("one", "two") else path,
    )
    scans: list[str] = []
    real_scandir = os.scandir

    def scandir(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
        if isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(str(tree)):
            scans.append(os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    pattern = f"{tree}/**/SKILL.md"
    globs = [pattern, f"{later.parent.parent}/*/SKILL.md"]
    with caplog.at_level(logging.WARNING, logger=kas_skill_scope.logger.name):
        if reader == "matched_files":
            assert kas_skill_scope._matched_files(globs) == [tree / "SKILL.md", later]
        elif reader == "skill_names":
            assert kas_skill_scope.skill_names(globs) == {"root", "kept"}
        else:
            names, complete = kas_skill_scope._skill_files(globs, ordered=reader == "ordered")
            assert complete is False
            assert names == {str(tree / "SKILL.md"): "root", str(later): "kept"}
    assert len(scans) == 2 + 50
    expected = [_stopped(pattern, 50)]
    if reader == "skill_names":
        expected.append(
            "KAS skill scope: more than 50 skill files matched, or a walk listed more folders "
            "than that; the rest are left out"
        )
    assert _logged(caplog) == expected


@pytest.mark.parametrize("reader", _READERS)
@pytest.mark.parametrize("link", [None, "entry", "literal part"])
def test_only_the_folders_below_a_followed_link_count_toward_the_folder_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reader: str,
    link: str | None,
) -> None:
    """Like glob, the walk lists every folder of a tree without links. The same tree
    behind a link that the walk follows stops at the folder bound. The link can be an
    entry that a wildcard part lists or a literal part after the wildcard. One warning
    then names the pattern."""
    levels = [f"level-{i}" for i in range(6)]
    real = tmp_path / "real"
    _skill(real.joinpath(*levels), "bottom")
    tree = tmp_path / "skills"
    (tree / "team").mkdir(parents=True)
    if link is None:
        real.rename(tree / "team" / "deep")
    else:
        make_dir_link(tree / "team" / "deep", real)
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 3)
    monkeypatch.setattr(kas_skill_scope, "_admitted", lambda path: path)
    pattern = f"{tree}/*/deep/**/SKILL.md" if link == "literal part" else f"{tree}/**/SKILL.md"
    with caplog.at_level(logging.WARNING, logger=kas_skill_scope.logger.name):
        found = _read(reader, pattern)
    if link is None:
        assert found == [str(tree.joinpath("team", "deep", *levels, "bottom", "SKILL.md"))]
        assert _logged(caplog) == []
    else:
        assert found == [] and _logged(caplog) == [_stopped(pattern, 3)]


@pytest.mark.parametrize("reader", _READERS)
def test_a_link_to_a_share_is_refused_before_anything_runs_through_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    """The real check runs, and only the link's own target is stood in for. A link
    whose target is a UNC share is left out, and nothing lists or stats through it."""
    tree, link, _target = _tree_with_a_link(tmp_path)
    _windows_walk(monkeypatch)
    monkeypatch.setattr(platform_compat, "first_linked_ancestor", lambda _path: None)
    real_readlink = os.readlink
    monkeypatch.setattr(
        os,
        "readlink",
        lambda path, *a, **k: (
            r"\\evil-host\share" if os.fspath(path) == str(link) else real_readlink(path, *a, **k)
        ),
    )
    probes = _probes_below(monkeypatch, link)

    found = _read(reader, str(tree / "*" / "SKILL.md"))
    assert found == [str(tree / "kept" / "SKILL.md")]
    assert probes == []


@pytest.mark.parametrize("reader", _READERS)
def test_an_admitted_link_is_probed_by_its_vetted_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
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
    found = _read(reader, str(tree / "*" / "SKILL.md"))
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
    probes = _probes_below(monkeypatch, tree)
    assert kas_skill_scope._skill_files([str(tree / "*" / "SKILL.md")]) == ({}, True)
    assert probes == []


def test_the_windows_walk_matches_what_glob_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every link admitted as it is, the walk finds what ``glob.iglob`` finds
    for each kind of pattern part. glob spells a folder that ``**`` ends on with a
    trailing separator. The walk does not, so the comparison drops that separator."""
    tree = tmp_path / "tree[1]"
    for folder in ("a", "b", "a/x", "a/x/y", ".hidden", "b/.dot", "c"):
        _skill(tree, folder)
    (tree / "a" / "notes.md").write_text("notes\n", encoding="utf-8")
    make_dir_link(tree / "linked", tree / "a")
    root = glob.escape(str(tree))
    patterns = [
        f"{root}/*/SKILL.md",
        f"{root}/**/SKILL.md",
        f"{root}/**",
        f"{root}/a/*",
        f"{root}/.h*/SKILL.md",
        f"{root}/[ab]/SKILL.md",
        f"{root}/*/*/SKILL.md",
        f"{root}/**/x/**/SKILL.md",
        f"{root}/a/x/SKILL.md",
        f"{root}/missing/*/SKILL.md",
        glob.escape(str(tree / "c" / "SKILL.md")),
    ]
    expected = {
        pattern: sorted({match.rstrip(os.sep) for match in glob.glob(pattern, recursive=True)})
        for pattern in patterns
    }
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
    assert glob.glob(pattern, recursive=True) == []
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
    real = platform_compat_links.is_link_or_junction

    def is_link_or_junction(path: Any) -> bool:
        tested.append(os.fspath(path))
        return real(path)

    monkeypatch.setattr(platform_compat_links, "is_link_or_junction", is_link_or_junction)
    found = [match for match, _probe in kas_skill_scope._matches(f"{tree}/**/SKILL.md")]
    assert found == [str(kept)]
    assert tested == [str(kept)]


def test_a_link_back_up_its_tree_stops_at_the_depth_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link whose vetted target is an ancestor folder gives a ``**`` walk a cycle.
    The walk stops at ``_MAX_RECURSIVE_DEPTH`` folders below the prefix."""
    tree = tmp_path / "skills"
    _skill(tree, "kept")
    loop = tree / "kept" / "loop"
    make_dir_link(loop, tree)
    _windows_walk(monkeypatch)
    monkeypatch.setattr(kas_skill_scope, "_MAX_RECURSIVE_DEPTH", 4)
    monkeypatch.setattr(
        kas_skill_scope,
        "_admitted",
        lambda path: str(tree) if Path(path).name == "loop" else path,
    )
    found = [match for match, _probe in kas_skill_scope._matches(f"{tree}/**/SKILL.md")]
    depths = sorted(len(Path(match).relative_to(tree).parts) for match in found)
    assert depths == [2, 4]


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
    names, complete = kas_skill_scope._skill_files([str(tree / "*" / "SKILL.md")])
    assert complete is True
    assert names == {str(tree / "far" / "SKILL.md"): "far"}
