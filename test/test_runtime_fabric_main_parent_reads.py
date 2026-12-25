"""``runtime_fabric_main_parent`` reads main's tree with lazy fetching off: a blob a
blobless clone lacks skips the test with that reason; every other failed read is red.
A pin that does not match skips only at a depth-1 checkout of a merge (S16), and where the
main the tree holds cannot be named or holds this PR (M1, landed mode)."""

from __future__ import annotations

import os
import subprocess
import sys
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
    (seed / "a.txt").write_bytes(b"one\n")  # the same blob on every platform
    _git(seed, "add", "a.txt")
    _git(seed, "commit", "-q", "-m", "first")
    first = _git(seed, "rev-parse", "HEAD")
    (seed / "a.txt").write_bytes(b"two\n")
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


@pytest.fixture
def merge_clone(tmp_path: Path, monkeypatch):
    """``clone(branch, depth)``: a clone of a seed whose ``merged`` branch is a merge
    (first parent ``main``) and whose ``single`` branch is not, set as ``mp.REPO``."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    for name in ("base", "main"):
        (seed / f"{name}.txt").write_text(name, encoding="utf-8")
        _git(seed, "add", f"{name}.txt")
        _git(seed, "commit", "-q", "-m", name)
        if name == "base":
            _git(seed, "branch", "ours")
    _git(seed, "checkout", "-q", "ours")
    (seed / "ours.txt").write_text("ours", encoding="utf-8")
    _git(seed, "add", "ours.txt")
    _git(seed, "commit", "-q", "-m", "ours")
    _git(seed, "branch", "single")
    _git(seed, "checkout", "-q", "main")
    _git(seed, "merge", "-q", "--no-ff", "-m", "merge", "ours")
    _git(seed, "branch", "merged")

    def clone(branch: str, depth: int | None) -> Path:
        dest = tmp_path / f"{branch}-{depth}"
        extra = ["--depth", str(depth)] if depth else []
        _git(tmp_path, "clone", "-q", *extra, "--branch", branch, seed.as_uri(), str(dest))
        monkeypatch.setattr(mp, "REPO", dest)
        return dest

    return clone


def _judged_red(ours, pin) -> None:
    """The caller's assert judges *ours* against the pin: a skip would hide the red."""
    try:
        assert ours == mp.static_pin(ours, pin, "the value")
    except pytest.skip.Exception as skipped:
        pytest.fail(f"skipped instead of red: {skipped}")
    except AssertionError:
        return
    pytest.fail("a stale pin passed")


def test_a_stale_pin_at_a_depth_one_merge_skips_with_the_reason(merge_clone):
    merge_clone("merged", 1)
    assert mp.main_parent() is None
    with pytest.raises(pytest.skip.Exception) as skipped:
        mp.static_pin("ours", "pin", "the value")
    why = str(skipped.value)
    for part in ("S16: the value is 'ours'", "depth 1", sys.platform, "depth-2 jobs"):
        assert part in why, why


def test_a_stale_dict_pin_names_the_keys_that_differ(merge_clone):
    merge_clone("merged", 1)
    with pytest.raises(pytest.skip.Exception, match="keys b, c"):
        mp.static_pin({"a": 1, "b": 2, "c": 3}, {"a": 1, "b": 9}, "the lists")


def test_main_value_at_a_depth_one_merge_skips_a_stale_pin(merge_clone, tmp_path):
    merge_clone("merged", 1)
    with pytest.raises(pytest.skip.Exception, match="S16: the digest"):
        mp.main_value(tmp_path, "print(1)", "pin", ours="ours", what="the digest")


def test_an_equal_pin_at_a_depth_one_merge_is_judged_and_passes(merge_clone, tmp_path):
    merge_clone("merged", 1)
    assert mp.static_pin("same", "same", "the value") == "same"
    assert mp.main_value(tmp_path, "print(1)", "same", ours="same", what="x") == "same"


@pytest.mark.parametrize("branch", ["merged", "single"])
def test_a_stale_pin_where_main_is_named_stays_red(merge_clone, branch, capsys):
    merge_clone(branch, None)  # a full clone: origin/main names the main the tree holds
    _judged_red("ours", "pin")
    # The red test's report carries the captured line naming the spec section (M4).
    out = capsys.readouterr().out
    assert "the value is 'ours'" in out and mp._merge_module().SPEC in out, out


@pytest.mark.parametrize("branch, depth", [("merged", 2), ("single", 1)])
def test_a_stale_pin_with_no_main_ref_skips_naming_it(merge_clone, branch, depth):
    """A single-branch clone with no main ref and no merge of main: nothing tells main's
    edit from ours, so the mismatch is not judged and the skip says why (M1). CI's merge
    names main by its first parent, so no CI job is this clone."""
    merge_clone(branch, depth)
    with pytest.raises(pytest.skip.Exception, match="not its pin, and no main ref"):
        mp.static_pin("ours", "pin", "the value")
    assert mp.static_pin("same", "same", "the value") == "same"


def test_a_stale_pin_outside_a_repository_stays_red(tmp_path, monkeypatch):
    monkeypatch.setattr(mp, "REPO", tmp_path)  # git fails: no reason, no skip
    _judged_red("ours", "pin")
