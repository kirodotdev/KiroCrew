"""``runtime_fabric_main_parent`` reads main's tree with lazy fetching off: a blob a
blobless clone lacks skips the test with that reason; every other failed read is red."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import runtime_fabric_main_parent as mp
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    env.update(git_maintenance_off_entries(env))
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


def _stays_red(read) -> None:
    """*read* raises git's error: a skip here would hide a real failure."""
    try:
        read()
    except pytest.skip.Exception as skipped:
        pytest.fail(f"skipped instead of red: {skipped}")
    except subprocess.CalledProcessError:
        return
    pytest.fail("the read succeeded")


@pytest.fixture
def partial(tmp_path: Path, monkeypatch) -> tuple[Path, str]:
    """A blobless clone at its second commit, and the first commit, whose ``a.txt``
    blob the clone never fetched. The seed is removed, so nothing can serve it."""
    has_flag = not subprocess.run(
        ["git", "--no-lazy-fetch", "version"], capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
    ).returncode
    if not has_flag:
        pytest.skip("this git predates GIT_NO_LAZY_FETCH")
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "a.txt").write_text("one\n", encoding="utf-8")
    _git(seed, "add", "a.txt")
    _git(seed, "commit", "-q", "-m", "first")
    first = _git(seed, "rev-parse", "HEAD")
    (seed / "a.txt").write_text("two\n", encoding="utf-8")
    _git(seed, "commit", "-q", "-am", "second")
    _git(seed, "config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "partial"
    _git(
        tmp_path,
        "-c",
        "protocol.file.allow=always",
        "clone",
        "-q",
        "--filter=blob:none",
        seed.as_uri(),
        str(clone),
    )
    _git(clone, "remote", "set-url", "origin", (tmp_path / "gone").as_uri())
    monkeypatch.setattr(mp, "REPO", clone)
    return clone, first


@pytest.mark.parametrize("read", ["show", "archive"])
def test_a_blob_the_blobless_clone_lacks_skips_with_the_reason(partial, tmp_path, read):
    _clone, first = partial
    with pytest.raises(pytest.skip.Exception, match="not in this blobless clone"):
        if read == "show":
            mp.main_file(first, "a.txt")
        else:
            mp._git_bytes("archive", "--format=tar", first, "a.txt")


def test_a_blob_the_clone_holds_is_read(partial):
    clone, _first = partial
    assert mp.main_file(_git(clone, "rev-parse", "HEAD"), "a.txt") == b"two\n"


def test_a_path_missing_from_mains_tree_stays_red(partial):
    _clone, first = partial
    _stays_red(lambda: mp.main_file(first, "no-such-file.txt"))


def test_a_missing_blob_outside_a_partial_clone_stays_red(partial):
    clone, first = partial
    _git(clone, "config", "--unset", "remote.origin.promisor")
    _stays_red(lambda: mp.main_file(first, "a.txt"))
