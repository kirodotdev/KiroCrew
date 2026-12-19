"""How the file diff engine reads git's own rules: encodings, ignores, limits.

Each case runs ``engine.compute`` against a throwaway repository under ``tmp_path`` and
checks the verdict against what ``git diff`` / ``git status`` answer for the same file.
"""

from __future__ import annotations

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


def test_single_byte_working_tree_codecs_are_only_those_git_agrees_with() -> None:
    for name, codec in (("iso-8859-1", "latin-1"), ("LATIN1", "latin-1"), ("ASCII", "ascii")):
        assert sides._text_encoding(name) == codec
    assert sides._text_encoding("ISO-8859-15") == "iso8859-15"
    for name in ("CP1252", "WINDOWS-1252", "SHIFT_JIS", "UTF-7"):
        assert sides._text_encoding(name) is None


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
