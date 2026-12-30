# SPDX-License-Identifier: Apache-2.0
"""An isolated ``spawn_run`` worker gets a git worktree of its own, beside the repository.

``crewmate_worktree.make_run_worktree`` makes ``<parent>/<repo>-wt-<run id>``
detached at the HEAD of the checkout the task's cwd is in, only under an allowed
root; ``remove_run_worktree`` removes it only while it is clean, and
``source_path`` maps it back to the repository so a profile binding still applies.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _commit_in,
    _git,
    _half_removing_git,
    _init,
    _not_a_worktree_reason,
    edition_runtime_fixture,
    git_here_fixture,
)
from path_identity import lists_worktree

from kiro_crew import crewmate_worktree as cw
from kiro_crew.platform.defaults import DefaultAgentRuntime
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import default_timeout

RUN_A = "0123456789abcdef"
RUN_B = "fedcba9876543210"


@pytest.fixture
def projects(tmp_path, git_here):  # noqa: F811
    root = tmp_path / "projects"
    repo = root / "tasklog"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "a.md").write_text("a\n", encoding="utf-8")
    _init(repo)
    return str(root), str(repo)


def _dest(repo: str, run_id: str) -> str:
    return os.path.join(os.path.dirname(repo), f"tasklog-wt-{run_id}")


def _registered(repo: str) -> str:
    return _git(repo, "worktree", "list", "--porcelain")


def test_run_id_shape_matches_the_run_id_length():
    from kiro_crew import subagent

    assert cw._RUN_ID_RE.pattern == "[0-9a-f]{%d}" % subagent._RUN_ID_HEX_CHARS == "[0-9a-f]{16}"


def test_made_beside_the_repository_detached_at_head_with_the_subfolder_mapped(projects):
    root, repo = projects
    head = _git(repo, "rev-parse", "HEAD")
    made = cw.make_run_worktree(os.path.join(repo, "docs"), RUN_A, [root])
    assert made.path == _dest(repo, RUN_A)
    assert made.source_cwd == os.path.join(repo, "docs")
    assert made.base == head
    assert made.cwd == os.path.join(made.path, "docs")
    assert _git(made.path, "rev-parse", "HEAD") == head
    assert _git(made.path, "branch", "--show-current") == ""  # detached
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "branch", "--show-current") == "main"


def test_uncommitted_changes_in_the_source_are_not_carried_over(projects):
    root, repo = projects
    with open(os.path.join(repo, "README.md"), "a", encoding="utf-8") as fh:
        fh.write("local edit\n")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    assert _git(made.path, "status", "--porcelain") == ""


def test_two_run_ids_get_two_worktrees(projects):
    root, repo = projects
    a = cw.make_run_worktree(repo, RUN_A, [root])
    b = cw.make_run_worktree(repo, RUN_B, [root])
    assert a.path != b.path
    listing = _registered(repo)
    assert lists_worktree(listing, a.path) and lists_worktree(listing, b.path)


def test_the_same_run_id_twice_reuses_the_worktree(projects):
    root, repo = projects
    a = cw.make_run_worktree(repo, RUN_A, [root])
    _commit_in(a.path, "work.txt", "work")
    again = cw.make_run_worktree(a.cwd, RUN_A, [root])
    assert again.path == a.path
    assert again.cwd == a.path


@pytest.mark.parametrize("reason", ["initializing", "kept by hand"])
def test_a_tree_git_still_locks_as_an_unfinished_add_is_not_reused(projects, reason):
    """An add killed partway leaves its registration, part of its tree and git's own lock.

    Made again for that run id, such a tree is refused, never handed to the worker.
    A lock with any other reason is someone's own, and the tree is reused as it is.
    """
    root, repo = projects
    dest = _dest(repo, RUN_A)
    _git(repo, "worktree", "add", "--no-checkout", "--detach", dest, "HEAD")
    _git(repo, "worktree", "lock", "--reason", reason, dest)
    if reason == "initializing":
        with pytest.raises(cw.WorktreeRefused, match="from a worktree add that did not finish"):
            cw.make_run_worktree(repo, RUN_A, [root])
        assert os.listdir(dest) == [".git"]
        assert lists_worktree(_registered(repo), dest)
    else:
        assert cw.make_run_worktree(repo, RUN_A, [root]).path == dest


def test_a_clean_worktree_is_removed_and_the_source_untouched(projects):
    root, repo = projects
    branches = _git(repo, "branch", "--list")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert report.removed and report.kept_because == "" and report.commit_count == 0
    assert not os.path.exists(made.path)
    assert not lists_worktree(_registered(repo), made.path)
    assert _git(repo, "branch", "--list") == branches
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("keep_dotgit", [False, True])
def test_a_folder_a_half_completed_git_removal_left_is_cleared(projects, monkeypatch, keep_dotgit):
    """Cleared where the platform has a pinned tree walk; on Windows, where only an
    empty folder is removed, the folder git left files in is kept, partly removed."""
    from kiro_crew import crewmate_worktree_leftover as left
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree as wt

    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    monkeypatch.setattr(wt, "_run_git", _half_removing_git(wt._run_git, keep_dotgit=keep_dotgit))
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    if not pinned_fs.supports_pinned_tree_walk():
        assert not report.removed
        assert report.kept_because.startswith(f"{left.PARTLY_REMOVED}: ")
        assert os.path.isdir(made.path)
        assert not lists_worktree(_registered(repo), made.path)
        return
    assert report.removed and report.kept_because == ""
    assert not os.path.lexists(made.path)
    assert not lists_worktree(_registered(repo), made.path)


def test_a_half_removed_folder_that_stays_is_kept_with_both_reasons(projects, monkeypatch):
    from kiro_crew import crewmate_worktree_leftover as left
    from kiro_crew.dashboard.handlers import worktree as wt
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    monkeypatch.setattr(wt, "_run_git", _half_removing_git(wt._run_git))
    monkeypatch.setattr(leftovers, "remove_leftover", lambda *_a, **_k: "held")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because.startswith(f"{left.PARTLY_REMOVED}: ")
    assert report.kept_because != f"{left.PARTLY_REMOVED}: "  # git's own error follows


def test_a_commit_keeps_the_worktree_and_is_reported(projects):
    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    _commit_in(made.path, "work.txt", "work")
    sha = _git(made.path, "rev-parse", "--short", "HEAD")
    peek = cw.remove_run_worktree(made.path, made.base, RUN_A, remove=False)
    assert not peek.removed and peek.commit_count == 1 and peek.commits[0].startswith(sha[:7])
    assert os.path.isdir(made.path)
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed and report.kept_because == "it has commits"
    assert report.commit_count == 1
    assert os.path.isdir(made.path)


def test_an_uncommitted_change_keeps_the_worktree(projects):
    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    with open(os.path.join(made.path, "new.txt"), "w", encoding="utf-8") as fh:
        fh.write("wip\n")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed and report.kept_because == "it has uncommitted changes"
    assert os.path.isdir(made.path)


def test_a_new_file_keeps_the_worktree_when_status_hides_untracked_files(projects):
    root, repo = projects
    _git(repo, "config", "status.showUntrackedFiles", "no")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    with open(os.path.join(made.path, "new.txt"), "w", encoding="utf-8") as fh:
        fh.write("wip\n")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed and report.kept_because == "it has uncommitted changes"
    assert os.path.isfile(os.path.join(made.path, "new.txt"))


def test_only_an_ignored_file_keeps_the_worktree(projects):
    root, repo = projects
    with open(os.path.join(repo, ".gitignore"), "w", encoding="utf-8") as fh:
        fh.write("out/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    os.mkdir(os.path.join(made.path, "out"))
    with open(os.path.join(made.path, "out", "r.bin"), "w", encoding="utf-8") as fh:
        fh.write("x")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed and report.kept_because.startswith("it holds ignored files")
    assert os.path.isdir(made.path)


@pytest.mark.parametrize(
    ("flag", "edited"),
    [("--assume-unchanged", True), ("--skip-worktree", True), ("--skip-worktree", False)],
)
def test_a_flagged_file_still_in_the_folder_keeps_the_worktree(projects, flag, edited):
    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    tracked = os.path.join(made.path, "docs", "a.md")
    _git(made.path, "update-index", flag, "docs/a.md")
    if edited:
        with open(tracked, "w", encoding="utf-8") as fh:
            fh.write("unsaved work\n")
        assert _git(made.path, "status", "--porcelain") == ""  # the flag hides the edit
    else:
        os.remove(tracked)
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    if edited:
        assert not report.removed and "docs/a.md" in report.kept_because
        with open(tracked, encoding="utf-8") as fh:
            assert fh.read() == "unsaved work\n"
    else:  # absent, as a sparse checkout leaves it: nothing on disk to lose
        assert report.removed and not os.path.exists(made.path)
        assert not lists_worktree(_registered(repo), made.path)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_flagged_file_with_a_name_that_is_not_utf8_keeps_the_worktree(projects, flag):
    root, repo = projects
    name = b"draft-\xff.txt"
    try:
        with open(os.path.join(os.fsencode(repo), name), "wb") as fh:
            fh.write(b"draft\n")
    except OSError as exc:  # APFS and NTFS refuse a file name that is not UTF-8
        pytest.skip(f"this filesystem refuses a file name that is not UTF-8: {exc}")
    _git(repo, "add", os.fsdecode(name))
    _git(repo, "commit", "-q", "-m", "draft")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    tracked = os.path.join(os.fsencode(made.path), name)
    _git(made.path, "update-index", flag, os.fsdecode(name))
    with open(tracked, "wb") as fh:
        fh.write(b"unsaved work\n")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed and "draft-\ufffd.txt" in report.kept_because
    report.kept_because.encode("utf-8")  # safe for a log line or a JSON answer
    with open(tracked, "rb") as fh:
        assert fh.read() == b"unsaved work\n"


@pytest.mark.skipif(os.name != "nt", reason="the 260-character path limit is Windows'")
def test_a_flagged_file_past_the_windows_path_limit_keeps_the_worktree(tmp_path, monkeypatch):
    """Spelled plainly, a file past 260 characters cannot be seen on Windows, so a flagged
    deep file read as absent and `git worktree remove` would delete its unsaved edit."""
    from test_worktree_create import _passthrough_spawn

    monkeypatch.setattr(cw._wt(), "sandboxed_spawn_argv", _passthrough_spawn)
    root = tmp_path / "projects"
    repo = root / "tasklog"
    if len(str(repo)) > 200:
        pytest.skip("the temp folder leaves no room for a deep name under 260 characters")
    _init(repo)
    name = "d/" + "x" * (250 - len(str(repo)) - 3)  # fits in the repository, not beside it
    (repo / "d").mkdir()
    (repo / name).write_text("deep\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", "deep")
    dest = _dest(str(repo), RUN_A)
    _git(repo, "-c", "core.longpaths=true", "worktree", "add", "-q", "--detach", dest, "HEAD")
    _git(dest, "-c", "core.longpaths=true", "update-index", "--skip-worktree", name)
    deep = "\\\\?\\" + os.path.join(dest, *name.split("/"))
    with open(deep, "w", encoding="utf-8") as fh:
        fh.write("unsaved work\n")
    report = cw.remove_run_worktree(dest, _git(repo, "rev-parse", "HEAD"), RUN_A)
    assert not report.removed and name in report.kept_because
    with open(deep, encoding="utf-8") as fh:
        assert fh.read() == "unsaved work\n"


def _add_submodules(repo: str, tmp_path, *paths: str) -> None:
    """Commit a real submodule, cloned from a local repository, at each of *paths*."""
    source = _init(tmp_path / "sub-source")
    for path in paths:
        _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", source, path)
    _git(repo, "commit", "-q", "-m", "submodules")


@pytest.mark.parametrize(
    "written", ["worker-notes.txt", os.path.join("deep", "er", "notes.txt"), "empty-folder"]
)
def test_a_file_in_an_uninitialised_submodule_folder_keeps_the_worktree(
    projects, tmp_path, written
):
    """``git worktree add`` leaves a submodule's folder empty and uninitialised: a file
    a worker writes there is in no repository, so ``status`` never lists it."""
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    sub = os.path.join(made.path, "vendor", "sub")
    assert os.listdir(sub) == []
    target = os.path.join(sub, written)
    if written == "empty-folder":
        os.mkdir(target)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("unsaved work\n")
    for ignore in ("all", "none"):
        listed = _git(
            made.path,
            "status",
            "--porcelain",
            "--untracked-files=all",
            f"--ignore-submodules={ignore}",
        )
        assert listed == ""
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds files in a submodule folder (vendor/sub)"
    assert os.path.isdir(target) if written == "empty-folder" else os.path.isfile(target)
    assert lists_worktree(_registered(repo), made.path)


def test_only_the_submodule_folder_holding_a_file_is_named(projects, tmp_path):
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/one", "vendor/two")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    with open(os.path.join(made.path, "vendor", "two", "n.txt"), "w", encoding="utf-8") as fh:
        fh.write("x\n")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds files in a submodule folder (vendor/two)"


def test_a_clean_worktree_with_an_empty_submodule_folder_is_removed(projects, tmp_path):
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert report.removed and report.kept_because == ""
    assert not os.path.exists(made.path)


def test_the_head_tree_read_names_no_submodule_path(projects, tmp_path, monkeypatch):
    """Hundreds of submodule paths on one ``ls-tree`` line can pass Windows'
    32,767-character limit; the read takes the whole tree instead."""
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/one", "vendor/two")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    wt = cw._wt()
    real = wt._run_git
    argvs: list[list[str]] = []

    def spy(argv, *args, **kwargs):
        argvs.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(wt, "_run_git", spy)
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert report.removed and report.kept_because == ""
    reads = [argv for argv in argvs if "ls-tree" in argv]
    assert reads and all(not any("vendor/" in arg for arg in argv) for argv in reads)


def test_a_missing_submodule_folder_is_left_to_gits_own_refusal(projects, tmp_path):
    """``git worktree remove`` itself refuses a tree whose submodule folder is gone."""
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    os.rmdir(os.path.join(made.path, "vendor", "sub"))
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed and report.kept_because
    assert lists_worktree(_registered(repo), made.path)


def test_a_checked_out_submodule_keeps_the_worktree(projects, tmp_path):
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    _git(made.path, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds files in a submodule folder (vendor/sub)"
    assert os.path.isfile(os.path.join(made.path, "vendor", "sub", "README.md"))


def test_a_gitlink_staged_at_another_commit_keeps_the_worktree(projects, tmp_path):
    """``status --ignore-submodules=all`` does not show it."""
    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    _git(made.path, "update-index", "--cacheinfo", f"160000,{made.base},vendor/sub")
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds a staged submodule change (vendor/sub)"


@pytest.mark.parametrize("walk", ["pinned", "by-name"])
@pytest.mark.parametrize("outside", ["holds-a-file", "empty", "no-sub"])
def test_a_linked_parent_of_a_submodule_folder_keeps_the_worktree_and_is_never_listed(
    projects, tmp_path, monkeypatch, outside, walk
):
    """A worker that points ``vendor`` elsewhere must not have the gateway list that
    place, or learn whether it holds the submodule's folder. ``by-name`` runs the
    walk a platform with no descriptor-relative open (Windows) takes."""
    from kiro_crew import pinned_fs

    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    if walk == "by-name":
        monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
    target = outside
    outside = tmp_path / "outside"
    outside.mkdir()
    if target != "no-sub":
        (outside / "sub").mkdir()
    if target == "holds-a-file":
        (outside / "sub" / "secret.txt").write_text("x\n", encoding="utf-8")
    vendor = os.path.join(made.path, "vendor")
    os.rmdir(os.path.join(vendor, "sub"))
    os.rmdir(vendor)
    make_dir_link(pathlib.Path(vendor), outside)
    outside_ids = {(st.st_dev, st.st_ino) for st in map(os.stat, (outside, *outside.iterdir()))}
    listed: list[object] = []
    real_scandir = os.scandir

    def spy(target=".", *args, **kwargs):
        st = os.fstat(target) if isinstance(target, int) else os.stat(target)
        if (st.st_dev, st.st_ino) in outside_ids:
            listed.append(target)
        return real_scandir(target, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", spy)
        report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds files in a submodule folder (vendor/sub)"
    assert listed == []
    assert is_link_or_junction(vendor) and os.path.isdir(outside)


@pytest.mark.parametrize("holds", [True, False])
def test_a_reparse_folder_that_keeps_its_own_contents_is_still_listed(
    projects, tmp_path, monkeypatch, holds
):
    """The by-name (Windows) walk refuses every reparse point; a cloud-files
    placeholder is no link, so its submodule folder is listed as main did."""
    from kiro_crew import pinned_fs

    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    placeholder = os.path.join(made.path, "vendor")
    if holds:
        with open(os.path.join(placeholder, "sub", "notes.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
    monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
    monkeypatch.setattr(pinned_fs, "is_reparse_point", lambda p: os.fspath(p) == placeholder)
    report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    if holds:
        assert not report.removed
        assert report.kept_because == "it holds files in a submodule folder (vendor/sub)"
    else:
        assert report.removed and report.kept_because == ""


_HOLDS_UNDER_ASCII = """
import json, os, sys
from kiro_crew.crewmate_worktree_disposable import _holds_anything
dest_hex, path = json.loads(sys.argv[1])
dest = os.fsdecode(bytes.fromhex(dest_hex))
print(json.dumps([sys.getfilesystemencoding(), _holds_anything(dest, path)]))
"""


@pytest.mark.skipif(
    os.name == "nt" or sys.platform == "darwin",
    reason="Windows and macOS file names are never encoded by the locale's codec",
)
def test_a_non_ascii_submodule_folder_is_found_under_another_file_name_codec(projects, tmp_path):
    """Git gives a gitlink path as UTF-8 bytes. A gateway whose file system codec is
    not UTF-8 must still open the folder those bytes name, not the text re-encoded."""
    from kiro_crew import crewmate_worktree_disposable as disposable

    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/caf\u00e9")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    listed = _git(made.path, "-c", "core.quotePath=false", "ls-tree", "-r", "-z", "HEAD")
    (path,) = disposable._gitlinks(listed, 2)
    with open(os.path.join(made.path, path, "notes.txt"), "w", encoding="utf-8") as fh:
        fh.write("unsaved work\n")
    child = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8=0",
            "-c",
            _HOLDS_UNDER_ASCII,
            json.dumps([os.fsencode(made.path).hex(), path]),
        ],
        env={**os.environ, "LC_ALL": "C", "LANG": "C", "PYTHONUTF8": "0"},
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert child.returncode == 0, child.stderr
    assert json.loads(child.stdout) == ["ascii", True]


@pytest.mark.skipif(os.name == "nt", reason="Windows file names are never encoded by a codec")
def test_a_submodule_name_the_codec_gives_back_as_other_bytes_holds_something(
    tmp_path, monkeypatch
):
    """Big5 and CP932 map two byte sequences to one character, so a decoded name can
    encode to bytes git never wrote; the walk would open the wrong folder."""
    from kiro_crew import crewmate_worktree_disposable as disposable

    (tmp_path / "vendor" / "sub").mkdir(parents=True)
    assert not disposable._holds_anything(str(tmp_path), "vendor/sub")
    real_fsdecode = os.fsdecode
    with monkeypatch.context() as mp:
        mp.setattr(os, "fsdecode", lambda name: real_fsdecode(name).replace("sub", "other"))
        assert disposable._holds_anything(str(tmp_path), "vendor/sub")


def test_a_control_character_in_a_submodule_path_is_escaped_in_the_reason(projects, caplog):
    root, repo = projects
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},odd\u2028name")
    _git(repo, "commit", "-q", "-m", "gitlink")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    folder = os.path.join(made.path, "odd\u2028name")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "n.txt"), "w", encoding="utf-8") as fh:
        fh.write("x\n")
    with caplog.at_level("WARNING", logger="kiro_crew.crewmate_worktree"):
        report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds files in a submodule folder (odd\\u2028name)"
    kept = [r.getMessage() for r in caplog.records if "kept:" in r.getMessage()]
    assert kept and all("\u2028" not in line and "odd\\u2028name" in line for line in kept)


class _PathTooLong(FileNotFoundError):
    """What Windows raises for a path past its length limit (``ERROR_FILENAME_EXCED_RANGE``)."""

    winerror = 206


def test_a_submodule_folder_past_the_windows_path_limit_keeps_the_worktree(
    projects, tmp_path, monkeypatch
):
    """A path-length failure is no proof the folder is missing, so the worker's
    file in it is kept rather than removed with the tree."""
    from kiro_crew import pinned_fs

    root, repo = projects
    _add_submodules(repo, tmp_path, "vendor/sub")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    folder = os.path.join(made.path, "vendor", "sub")
    with open(os.path.join(folder, "notes.txt"), "w", encoding="utf-8") as fh:
        fh.write("x\n")
    real_lstat, real_stat = os.lstat, os.stat

    def too_long(target):
        if os.fspath(target) == folder:
            raise _PathTooLong(2, "The filename or extension is too long", os.fspath(target))

    def lstat(target, *args, **kwargs):
        too_long(target)
        return real_lstat(target, *args, **kwargs)

    def stat_(target, *args, follow_symlinks=True, **kwargs):
        if not follow_symlinks:
            too_long(target)
        return real_stat(target, *args, follow_symlinks=follow_symlinks, **kwargs)

    monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", lstat)
        mp.setattr(os, "stat", stat_)
        report = cw.remove_run_worktree(made.path, made.base, RUN_A)
    assert not report.removed
    assert report.kept_because == "it holds files in a submodule folder (vendor/sub)"
    assert os.path.isfile(os.path.join(folder, "notes.txt"))


@pytest.mark.parametrize("reason", ["initializing", "kept by hand", None])
def test_a_tree_recorded_not_made_is_removed_forced_only_under_gits_add_lock(projects, reason):
    """An empty base is a record written before an add that never returned.

    Git's own ``initializing`` lock says the add was cut off: the tree goes, forced.
    Unlocked, or locked for any other reason, it is someone's and is kept.
    """
    _root, repo = projects
    dest = _dest(repo, RUN_A)
    _git(repo, "worktree", "add", "--no-checkout", "--detach", dest, "HEAD")
    if reason:
        _git(repo, "worktree", "lock", "--reason", reason, dest)
    report = cw.remove_run_worktree(dest, "", RUN_A)
    if reason == "initializing":
        assert report.removed and report.kept_because == ""
        assert not os.path.lexists(dest)
        assert not lists_worktree(_registered(repo), dest)
    else:
        assert not report.removed and report.kept_because
        assert os.path.isdir(dest) and lists_worktree(_registered(repo), dest)


def test_a_path_that_is_not_this_runs_folder_is_never_removed(projects):
    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    report = cw.remove_run_worktree(made.path, made.base, RUN_B)
    assert not report.removed and os.path.isdir(made.path)
    other = cw.make_run_worktree(repo, RUN_B, [root])
    assert not cw.remove_run_worktree(repo, made.base, RUN_A).removed
    assert os.path.isdir(repo) and os.path.isdir(other.path)


def test_a_cwd_in_no_repository_is_refused(tmp_path, git_here):  # noqa: F811
    plain = tmp_path / "projects" / "plain"
    plain.mkdir(parents=True)
    with pytest.raises(cw.WorktreeRefused, match="not in a git repository"):
        cw.make_run_worktree(str(plain), RUN_A, [str(tmp_path / "projects")])


def test_a_repository_the_edition_lays_out_per_worker_is_refused(projects, edition_runtime):
    root, repo = projects

    class _PerWorker(DefaultAgentRuntime):
        """A build that needs ``<workspace root>/src/<package>``, as a worker's own worktree has."""

        def worker_worktree_subpath(self, repo: str):
            return ("ws", "src", os.path.basename(repo))

    edition_runtime(_PerWorker())
    with pytest.raises(cw.WorktreeRefused, match="lays out each worker's worktree"):
        cw.make_run_worktree(repo, RUN_A, [root])
    assert not os.path.lexists(_dest(repo, RUN_A))
    assert _registered(repo).count("worktree ") == 1


def test_a_checkout_filter_is_refused(projects):
    root, repo = projects
    _git(repo, "config", "filter.x.smudge", "cat")
    with pytest.raises(cw.WorktreeRefused, match="checkout filter"):
        cw.make_run_worktree(repo, RUN_A, [root])
    assert not os.path.lexists(_dest(repo, RUN_A))


def test_an_existing_destination_is_refused(projects):
    root, repo = projects
    os.mkdir(_dest(repo, RUN_A))
    with pytest.raises(cw.WorktreeRefused, match="already exists"):
        cw.make_run_worktree(repo, RUN_A, [root])


def test_a_repository_with_no_parent_folder_is_refused(monkeypatch):
    monkeypatch.setattr(cw, "repo_root", lambda _p: os.path.abspath(os.sep))
    monkeypatch.setattr(cw, "_works_in_place", lambda _r: False)
    monkeypatch.setattr(cw, "_wt", lambda: type("W", (), {"_checkout_filter": lambda _r: ""}))
    with pytest.raises(cw.WorktreeRefused, match="no parent folder"):
        cw.make_run_worktree(os.path.abspath(os.sep), RUN_A, [os.path.abspath(os.sep)])


def test_no_allowed_root_beside_the_repository_is_refused(projects, tmp_path):
    root, repo = projects
    with pytest.raises(cw.WorktreeRefused, match="not under subagent_cwd_allowed_roots"):
        cw.make_run_worktree(repo, RUN_A, [repo])  # the repo itself, not its parent
    with pytest.raises(cw.WorktreeRefused, match="not under subagent_cwd_allowed_roots"):
        cw.make_run_worktree(repo, RUN_A, [str(tmp_path / "elsewhere")])


def test_a_bad_run_id_is_refused(projects):
    root, repo = projects
    with pytest.raises(cw.WorktreeRefused, match="not a run id"):
        cw.make_run_worktree(repo, "../escape", [root])


def test_a_failed_add_leaves_no_folder_registration_or_ref(projects, monkeypatch):
    root, repo = projects
    refs = _git(repo, "for-each-ref")
    wt = cw._wt()
    real_run = wt._run_git

    def failing(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: nope")
        return real_run(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", failing)
    with pytest.raises(cw.WorktreeRefused, match="fatal: nope"):
        cw.make_run_worktree(repo, RUN_A, [root])
    monkeypatch.setattr(wt, "_run_git", real_run)
    assert not os.path.lexists(_dest(repo, RUN_A))
    assert not lists_worktree(_registered(repo), _dest(repo, RUN_A))
    assert _git(repo, "for-each-ref") == refs


def test_the_unwind_with_no_branch_touches_no_ref(projects, monkeypatch):
    _root, repo = projects
    refs = _git(repo, "for-each-ref")
    calls = []
    wt = cw._wt()
    real_run = wt._run_git

    def spy(args, cwd, **kw):
        calls.append(list(args))
        return real_run(args, cwd, **kw)

    monkeypatch.setattr(wt, "_run_git", spy)
    wt._cleanup_partial(repo, _dest(repo, RUN_A), "", claimed=False, created=False)
    # The deregistration reads the listing back (and a lock reason when the
    # remove is refused); those read nothing a ref could notice.
    writes = [c for c in calls if c[:2] != ["worktree", "list"]]
    assert writes == [["worktree", "remove", _dest(repo, RUN_A)]]
    assert _git(repo, "for-each-ref") == refs


def test_a_stale_registration_goes_without_pruning_a_sibling_git_cannot_see(projects, tmp_path):
    """Another session's scratch worktree of the same repository is hidden from this
    gateway's sandboxed git and reads as prunable; rebuilding this run's worktree
    after its folder was deleted must drop only this run's registration."""
    root, repo = projects
    other_session = tmp_path / "scratch-of-another-session"
    sibling = other_session / "wt"
    _git(repo, "worktree", "add", "--detach", str(sibling), "HEAD")
    made = cw.make_run_worktree(repo, RUN_A, [root])
    shutil.rmtree(made.path)
    other_session.rename(tmp_path / "masked")
    again = cw.make_run_worktree(repo, RUN_A, [root])
    (tmp_path / "masked").rename(other_session)
    assert again.path == made.path
    assert _not_a_worktree_reason(str(sibling)) == ""


def test_a_symlinked_allowed_root_works(projects, tmp_path):
    root, repo = projects
    link = tmp_path / "linked"
    os.symlink(root, link)
    made = cw.make_run_worktree(os.path.join(str(link), "tasklog"), RUN_A, [str(link)])
    assert made.path == _dest(repo, RUN_A)
    assert os.path.isdir(made.path)


def test_a_parent_equal_to_the_root_and_a_nested_root_both_work(projects, tmp_path):
    root, repo = projects
    assert os.path.isdir(cw.make_run_worktree(repo, RUN_A, [root]).path)
    # The longest root holding the parent is the anchor; a wider one beside it is fine.
    assert os.path.isdir(cw.make_run_worktree(repo, RUN_B, [str(tmp_path), root]).path)


def test_a_folder_on_the_way_that_cannot_be_opened_is_refused_plainly(
    projects, tmp_path, monkeypatch
):
    from kiro_crew.pinned_fs import PinnedPathRefusal

    _root, repo = projects

    def refused(*_a, **_kw):
        raise PinnedPathRefusal("refusing to use the x: 'p' on the way to it is a link")

    monkeypatch.setattr(cw, "_claim_folder", refused)
    with pytest.raises(cw.WorktreeRefused) as exc:
        cw.make_run_worktree(repo, RUN_A, [str(tmp_path)])
    assert "cannot open" in str(exc.value) and "link" not in str(exc.value)
    assert not lists_worktree(_registered(repo), _dest(repo, RUN_A))


# ── source_path: a binding on the repository still applies in a run worktree ──


def test_a_run_worktree_maps_back_to_the_repository(projects):
    root, repo = projects
    made = cw.make_run_worktree(os.path.join(repo, "docs"), RUN_A, [root])
    assert cw.source_path(made.cwd) == os.path.join(os.path.realpath(repo), "docs")
    assert cw.source_path(made.path) == os.path.realpath(repo)


def test_a_follow_up_worktree_with_a_branch_slug_resolves_as_itself(projects):
    _root, repo = projects
    follow = _dest(repo, "fix-login")
    _git(repo, "worktree", "add", "-q", "-b", "fix/login", follow)
    assert cw.source_path(follow) == follow


def test_a_registered_worktree_elsewhere_does_not_map_back(projects, tmp_path):
    _root, repo = projects
    elsewhere = tmp_path / "mapped" / f"tasklog-wt-{RUN_A}"
    elsewhere.parent.mkdir()
    _git(repo, "worktree", "add", "-q", "--detach", str(elsewhere))
    assert cw.source_path(str(elsewhere)) == str(elsewhere)


def test_a_repository_named_with_the_infix_is_parsed_on_its_exact_prefix(
    tmp_path, git_here  # noqa: F811
):
    root = tmp_path / "projects"
    repo = _init(root / "foo-wt-bar")
    made = cw.make_run_worktree(repo, RUN_A, [str(root)])
    assert os.path.basename(made.path) == f"foo-wt-bar-wt-{RUN_A}"
    assert cw.source_path(made.path) == os.path.realpath(repo)
    # ``foo`` with ``bar-wt-<id>`` read on the first infix would be another repository.
    assert cw._is_run_worktree_of(repo, made.path)
    assert not cw._is_run_worktree_of(os.path.join(str(root), "foo"), made.path)


def test_a_path_with_no_infix_or_worktrees_folder_runs_no_git(monkeypatch, tmp_path):
    monkeypatch.setattr(cw, "_wt", lambda: pytest.fail("git was asked"))
    assert cw.source_path(str(tmp_path / "projects" / "tasklog")) == str(
        tmp_path / "projects" / "tasklog"
    )


def test_a_worker_in_a_run_worktree_keeps_the_repositorys_profile(projects):
    from kiro_crew.aws_project_profiles import resolve_project_profile

    root, repo = projects
    made = cw.make_run_worktree(repo, RUN_A, [root])
    assert resolve_project_profile({repo: "prod-readonly"}, made.cwd) == "prod-readonly"
