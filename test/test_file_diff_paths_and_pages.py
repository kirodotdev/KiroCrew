"""A repository reached through a linked folder, and the byte budget of a lines page.

git prints its toplevel resolved, so a path whose folder is reached through a link
must be made repo-relative from its resolved folder (Opus #1). A lines page carries
at most ``engine.PAGE_MAX_BYTES`` of text, at least one line, and the client steps by
the lines it got (GPT #4 / Opus #2).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import engine, index
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "real" / "repo"
    root.mkdir(parents=True)
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


@pytest.mark.skipif(os.name == "nt", reason="Windows drops a trailing space in a folder name")
def test_a_tracked_file_in_a_repo_whose_folder_ends_in_a_space_diffs_against_head(
    tmp_path: Path,
) -> None:
    root = tmp_path / "spaced "
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    _commit(root, "a.txt", b"one\ntwo\n")
    (root / "a.txt").write_bytes(b"one\nTWO\n")

    s = engine.compute(engine.DiffRequest(path=str(root / "a.txt"), base="head"))

    assert s.get("reason") is None, s
    assert (s["status"], s["old"]["exists"]) == ("modified", True)
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}


# ── a repository reached through a linked folder (Opus #1) ──


@pytest.fixture
def linked(repo: Path, tmp_path: Path) -> Path:
    """The repo's parent folder reached through a link: ``<tmp>/via -> <tmp>/real``."""
    via = tmp_path / "via"
    # A junction on Windows, a directory symlink elsewhere: both are followed.
    make_dir_link(via, tmp_path / "real")
    return via / "repo"


@pytest.mark.parametrize("base", ["head", "index", "ref:first"])
def test_a_tracked_file_under_a_linked_folder_diffs_against_its_base(
    repo: Path, linked: Path, base: str
) -> None:
    _commit(repo, "sub/a.txt", b"one\ntwo\nthree\n")
    _git(repo, "tag", "first")
    (repo / "sub" / "a.txt").write_bytes(b"one\nTWO\nthree\n")

    s = engine.compute(engine.DiffRequest(path=str(linked / "sub" / "a.txt"), base=base))

    assert s.get("reason") is None, s
    assert (s["status"], s["old"]["exists"]) == ("modified", True)
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}


def test_a_file_deleted_with_its_folder_under_a_linked_folder_shows_the_deletion(
    repo: Path, linked: Path
) -> None:
    _commit(repo, "gone/a.txt", b"one\ntwo\n")
    shutil.rmtree(repo / "gone")

    s = engine.compute(engine.DiffRequest(path=str(linked / "gone" / "a.txt")))

    assert s.get("reason") is None, s
    assert (s["old"]["exists"], s["new"]["exists"]) == (True, False)
    assert s["stats"]["deletions"] == 2


# ── a lines page has a byte budget (GPT #4 / Opus #2) ──


def _long_line_diff(repo: Path, width: int, count: int) -> str:
    rows = [(b"%04d" % i) + b"x" * (width - 4) for i in range(count)]
    f = _commit(repo, "w.txt", b"\n".join(rows) + b"\n")
    rows[0] = b"changed first"
    rows[-1] = b"changed last"
    f.write_bytes(b"\n".join(rows) + b"\n")
    s = engine.compute(engine.DiffRequest(path=str(f)))
    assert s.get("reason") is None, s
    return str(s["diff_id"])


def test_a_lines_page_stops_at_its_byte_budget(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "PAGE_MAX_BYTES", 2500)
    diff_id = _long_line_diff(repo, 1000, 20)

    page = engine.lines_page(diff_id, "new", 5, 10)

    assert page is not None and page["start"] == 5
    assert [line[:4] for line in page["lines"]] == ["0004", "0005"]
    assert sum(len(line.encode()) for line in page["lines"]) <= 2500
    # The client steps by the lines it received, and every line is reached once.
    seen: list[str] = []
    start = 2
    while start < 20:
        got = engine.lines_page(diff_id, "new", start, min(10, 20 - start))
        assert got is not None and got["lines"]
        seen.extend(line[:4] for line in got["lines"])
        start += len(got["lines"])
    assert seen == ["%04d" % i for i in range(1, 19)]


def test_a_lines_page_always_holds_one_line_past_the_budget(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "PAGE_MAX_BYTES", 10)
    diff_id = _long_line_diff(repo, 1000, 5)

    page = engine.lines_page(diff_id, "old", 2, 3)

    assert page is not None
    assert [line[:4] for line in page["lines"]] == ["0001"]
    assert len(page["lines"][0]) == 1000


def test_read_lines_without_a_budget_reads_the_count(tmp_path: Path) -> None:
    text = tmp_path / "t.txt"
    text.write_bytes(b"a\nbb\nccc\n")
    lines_bin = tmp_path / "t.lines.bin"
    index.index_lines(text, lines_bin)
    assert index.read_lines(text, lines_bin, 1, 3) == ["a", "bb", "ccc"]
    assert index.read_lines(text, lines_bin, 1, 3, max_bytes=3) == ["a", "bb"]


def test_a_page_is_charged_the_bytes_it_carries_not_the_bytes_of_the_source(tmp_path: Path) -> None:
    # A byte that is not UTF-8 is drawn as a four-character escape: ten of them are 40 bytes
    # of answer from 10 bytes of source, so a budget of 50 holds one such line, not two.
    text = tmp_path / "t.txt"
    text.write_bytes((b"\xe9" * 10 + b"\n") * 3)
    lines_bin = tmp_path / "t.lines.bin"
    index.index_lines(text, lines_bin)
    page = index.read_lines(text, lines_bin, 1, 3, max_bytes=50)
    assert len(page) == 1 and len(page[0].encode()) == 40
