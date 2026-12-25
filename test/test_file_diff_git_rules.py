"""How the file diff engine reads git's own rules: encodings, ignores, limits.

Each case runs ``engine.compute`` against a throwaway repository under ``tmp_path`` and
checks the verdict against what ``git diff`` / ``git status`` answer for the same file.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import cache, engine, sides
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


def _git(cwd: Path, *args: str) -> str:
    # The oracle reads attributes as the engine does: no host user or system attributes file.
    return subprocess.run(
        ["git", "-c", f"core.attributesFile={os.devnull}", *args],
        cwd=cwd,
        env={**_fixture_git_env(), "GIT_ATTR_NOSYSTEM": "1"},
        capture_output=True,
        check=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    _git(repo, "add", "-f", name)
    _git(repo, "commit", "-m", "c")
    return f


def _status(path: Path, **kw) -> str:
    return engine.compute(engine.DiffRequest(path=str(path), **kw))["status"]


def test_a_latin_1_working_tree_encoding_is_read(repo: Path) -> None:
    # git stores the UTF-8 blob and leaves ISO-8859-1 on disk: an untouched checkout is clean.
    _commit(repo, ".gitattributes", b"*.txt working-tree-encoding=ISO-8859-1\n")
    f = _commit(repo, "a.txt", "caf\u00e9 \u00ff\n".encode("latin-1"))
    assert _git(repo, "diff", "HEAD", "--name-only").split() == []
    assert _status(f) == "clean"
    f.write_bytes("caf\u00e9!\n".encode("latin-1"))
    assert _status(f) == "modified"


def test_a_shift_jis_working_tree_encoding_is_read_as_git_reads_it(repo: Path) -> None:
    # git's iconv maps 0x5c and 0x7e apart from Python's codec; the answer is git's own.
    _commit(repo, ".gitattributes", b"*.txt working-tree-encoding=SHIFT-JIS\n")
    try:
        f = _commit(repo, "a.txt", "\u65e5\u672c \\ ~\n".encode("shift_jis"))
    except subprocess.CalledProcessError:
        pytest.skip("this git's iconv has no SHIFT-JIS")
    assert _git(repo, "diff", "HEAD", "--name-only").split() == []
    assert _status(f) == "clean"
    f.write_bytes("\u65e5\u672c!\n".encode("shift_jis"))
    assert _status(f) == "modified"


def _stage_bytes(repo: Path, name: str, data: bytes) -> None:
    """Put *data* in the index for *name* as it is, with no conversion."""
    (repo / name).write_bytes(data)
    oid = _git(repo, "hash-object", "-w", "--no-filters", name).strip()
    _git(repo, "update-index", "--cacheinfo", f"100644,{oid},{name}")


def test_a_crlf_the_index_already_holds_is_kept_as_git_keeps_it(repo: Path) -> None:
    # Under `text=auto` git keeps a CRLF its index entry holds: against an LF HEAD the
    # CRLF file is a change, and against that index it is not.
    _commit(repo, ".gitattributes", b"* text=auto\n")
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    _stage_bytes(repo, "a.txt", b"one\r\ntwo\r\n")
    assert _git(repo, "diff", "HEAD", "--name-only").split() == ["a.txt"]
    assert _status(f) == "modified"
    assert _status(f, base="index") == "clean"


def test_a_spelled_out_text_set_is_no_text_rule(repo: Path) -> None:
    # `text=set` is the string `set`, which git reads as no rule; `check-attr` prints the
    # same word for the boolean.
    _commit(repo, ".gitattributes", b"a.txt text=set\nb.txt text\n")
    a = _commit(repo, "a.txt", b"one\ntwo\n")
    b = _commit(repo, "b.txt", b"one\ntwo\n")
    a.write_bytes(b"one\r\ntwo\r\n")
    b.write_bytes(b"one\r\ntwo\r\n")
    assert _git(repo, "diff", "HEAD", "--name-only").split() == ["a.txt"]
    assert (_status(a), _status(b)) == ("modified", "clean")


def test_an_attributes_file_outside_the_repository_declines_the_shortcut(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `core.autocrlf` would fold the CRLF, but the user's own attributes say `-text`: git
    # shows a change. The probe cannot read that file, so it never answers "clean".
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    _git(repo, "config", "core.autocrlf", "true")
    f.write_bytes(b"one\r\ntwo\r\n")
    xdg = tmp_path / "xdg"
    (xdg / "git").mkdir(parents=True)
    (xdg / "git" / "attributes").write_text("a.txt -text\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert _status(f) == "modified"
    # A `core.attributesFile` named in the repository's own config, in an included file of
    # the operator's global config, or in a global config, declines it the same way.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "none"))
    assert _status(f) == "clean"
    named = tmp_path / "attrs"
    named.write_text("a.txt text eol=crlf\n", encoding="utf-8")
    _git(repo, "config", "core.attributesFile", str(named))
    assert _status(f) == "modified"
    _git(repo, "config", "--unset", "core.attributesFile")
    inner = tmp_path / "inner.gitconfig"
    inner.write_text(f"[core]\n\tattributesFile = {named.as_posix()}\n", encoding="utf-8")
    config = tmp_path / "global.gitconfig"
    config.write_text(f"[include]\n\tpath = {inner.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    assert _status(f) == "modified"


def test_an_ident_or_filter_attribute_declines_the_shortcut(repo: Path) -> None:
    # Git collapses `$Id: ... $` while it reads a file in; the probe does not, so a file
    # under `ident` is never answered "clean" by it.
    _commit(repo, ".gitattributes", b"*.txt text eol=crlf ident\n")
    f = _commit(repo, "a.txt", b"$Id: old $\nx\n")
    f.write_bytes(b"$Id: old $\r\nx\r\n")
    assert _status(f) == "modified"


def test_the_operators_own_global_config_file_is_read(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An exported `GIT_CONFIG_GLOBAL` is the operator's own git config, not `~/.gitconfig`.
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")
    config = tmp_path / "global.gitconfig"
    config.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    assert _status(f) == "clean"


def _shortcut(path: Path, tmp_path: Path, deadline: float, bound: float) -> tuple[bool, bool]:
    """``worktree_matches_base`` for *path* against HEAD under *deadline*; *bound* stages it."""
    env = sides.git_env()
    where = sides.repo_of(str(path), env=env, deadline=bound)
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    base = sides.stage_git(f"HEAD:{where.rel}", where, staging / "old.raw", env=env, deadline=bound)
    work = staging / "new.raw"
    work.write_bytes(path.read_bytes())
    matched = sides.worktree_matches_base(base, work, where, env=env, deadline=deadline)
    return matched, base.oid != ""


def test_the_clean_shortcut_fails_to_no_not_to_a_refusal(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With no time left, or a probe that stalls, the file stays `modified`: the diff goes on.
    _commit(repo, ".gitattributes", b"*.txt text eol=crlf\n")
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")
    later = engine.time.monotonic() + FALLBACK_TIMEOUT_SECS  # flake-ok: a bound, not a barrier
    assert _shortcut(f, tmp_path, later, later) == (True, True)
    assert _shortcut(f, tmp_path, -math.inf, later) == (False, True)  # a deadline already passed
    real = sides.run_git

    def stall(args, **kwargs):
        if "hash-object" in args:
            raise sides.DiffRefusal("timeout")
        return real(args, **kwargs)

    monkeypatch.setattr(sides, "run_git", stall)
    assert _shortcut(f, tmp_path, later, later) == (False, True)


def _repo_of(path: Path, deadline: float) -> sides.Repo:
    return sides.repo_of(str(path), env={"PATH": "x"}, deadline=deadline)


def test_a_git_older_than_2_32_is_refused_before_any_repository_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []

    def fake(args, **kwargs):
        asked.append(args)
        if args != ["version"]:
            raise AssertionError(f"a repository command ran: {args}")
        return 0, version

    monkeypatch.setattr(sides, "_git_text", fake)
    for version in ("git version 2.28.0", "git version 2.31.8", "not a version"):
        with pytest.raises(sides.DiffRefusal) as refused:
            _repo_of(tmp_path / "a.txt", math.inf)
        assert (refused.value.reason, refused.value.detail) == ("unsafe_repo_driver", "git_too_old")
    version = "git version 2.32.0 (Apple Git-1)"
    with pytest.raises(AssertionError, match="rev-parse"):
        _repo_of(tmp_path / "a.txt", math.inf)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no `*` in a file name")
def test_an_ignored_file_named_like_a_glob_is_ignored(repo: Path) -> None:
    # `docs/` is ignored and `docs/README.md` force-added: as a pathspec over the index,
    # `*.md` would name the tracked README, and the untracked `*.md` would read as an addition.
    (repo / ".gitignore").write_text("docs/\n", encoding="utf-8")
    _commit(repo, "docs/README.md", b"r\n")
    glob = repo / "docs" / "*.md"
    glob.write_bytes(b"x\n")
    assert "!! docs/*.md" in _git(repo, "status", "--short", "--ignored")
    assert _status(glob) == "clean"


def test_a_text_past_gits_diff_limit_is_too_large(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `git diff` fails past xdiff's limit: the answer is the size refusal, not a failed read.
    f = _commit(repo, "a.txt", b"0123456789\n" * 2)
    f.write_bytes(b"abcdefghij\n" * 2)
    monkeypatch.setattr(engine, "GIT_DIFF_MAX_BYTES", 16)
    summary = engine.compute(engine.DiffRequest(path=str(f)))
    assert summary["reason"] == "too_large"
    assert summary["new"]["size"] == 22


def test_a_side_past_what_the_cache_budget_leaves_it_is_never_copied(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _commit(repo, "a.txt", b"0123456789\n" * 2)
    f.write_bytes(b"abcdefghij\n" * 2)
    monkeypatch.setattr(cache, "budget_bytes", lambda: 30)  # the base leaves 8 bytes
    copied: list[str] = []
    real_copy = sides._copy_fd

    def tracking_copy(src, dst, **kw):
        copied.append("" if dst is None else dst.name)
        return real_copy(src, dst, **kw)

    monkeypatch.setattr(sides, "_copy_fd", tracking_copy)
    summary = engine.compute(engine.DiffRequest(path=str(f)))
    assert summary["reason"] == "too_large"
    assert summary["new"]["size"] == 22 and "new.raw" not in copied
