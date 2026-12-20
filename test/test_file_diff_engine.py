"""The file diff engine (``dashboard/file_diff``): sides, redaction, git, index, cache, jobs.

Every case runs ``engine.compute`` synchronously in the test's own thread against a
throwaway git repository under ``tmp_path``; the cache lives under the per-test
``KIROCREW_HOME`` the conftest floor pins.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import io
import math
import os
import shutil
import stat
import string
import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import cache, engine, pair_budget, redact_stream, sides
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic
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
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


def _req(path: Path, **kw) -> engine.DiffRequest:
    return engine.DiffRequest(path=str(path), **kw)


def test_a_small_modified_file_carries_both_texts(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"one\ntwo\nthree\n")
    f.write_bytes(b"one\nTWO\nthree\n")

    s = engine.compute(_req(f))

    assert s["status"] == "modified"
    assert s["redacted"] is False
    assert s["stats"] == {"additions": 1, "deletions": 1, "hunks": 1}
    assert s["small"] == {"original": "one\ntwo\nthree\n", "current": "one\nTWO\nthree\n"}
    assert s["old"]["lines"] == 3 and s["new"]["lines"] == 3
    assert cache.entry(s["diff_id"]) is not None


def test_an_unchanged_file_is_clean_with_no_hunks(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"same\n")
    s = engine.compute(_req(f))
    assert s["status"] == "clean"
    assert s["stats"]["hunks"] == 0


def test_an_untracked_file_is_all_added(repo: Path) -> None:
    _commit(repo, "seed.txt", b"x\n")
    f = repo / "new.txt"
    f.write_bytes(b"a\nb\n")
    s = engine.compute(_req(f))
    assert s["status"] == "untracked"
    assert s["old"]["exists"] is False
    assert s["stats"]["additions"] == 2


def test_a_40_mb_file_diffs_whole_with_every_hunk(repo: Path) -> None:
    """No size cap below the 2 GiB hard ceiling: every changed line is a hunk."""
    count, stride = 840_000, 10_000
    lines = [b"line %07d some payload text to make it long enough\n" % i for i in range(count)]
    old = b"".join(lines)
    assert len(old) > 40 * 2**20
    f = _commit(repo, "big.txt", old)
    for i in range(0, count, stride):
        lines[i] = b"line %07d CHANGED\n" % i
    f.write_bytes(b"".join(lines))

    s = engine.compute(_req(f))

    assert s["status"] == "modified", s
    assert s["stats"]["hunks"] == count // stride
    assert s["stats"]["additions"] == s["stats"]["deletions"] == count // stride
    assert "small" not in s
    page = engine.hunks_page(s["diff_id"], 83, 5)
    assert page is not None and page["total"] == 84
    assert [h["index"] for h in page["hunks"]] == [83]
    assert "+line 0830000 CHANGED" in page["hunks"][0]["patch"]
    tail = engine.lines_page(s["diff_id"], "old", count - 1, 10)
    assert tail is not None
    assert tail["lines"] == [
        "line %07d some payload text to make it long enough" % i for i in (count - 2, count - 1)
    ]
    assert tail["total_lines"] == count


def test_an_entry_evicted_during_the_page_read_is_expired_not_a_crash(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [f"r{i}" for i in range(50)]
    f = _commit(repo, "ev.txt", ("\n".join(rows) + "\n").encode())
    rows[5] = "changed"
    f.write_bytes(("\n".join(rows) + "\n").encode())
    diff_id = engine.compute(_req(f))["diff_id"]
    assert engine.hunks_page(diff_id, 0, 10) is not None  # the entry is there

    real_count = engine.index.hunk_count
    calls: list[Path] = []

    def evicted(path: Path) -> int:
        # ``read_hunks`` counts first and succeeds; the page's own count is the
        # second call, after another computation trimmed the cache.
        calls.append(path)
        if len(calls) == 1:
            return real_count(path)
        raise FileNotFoundError("hunks.bin")

    monkeypatch.setattr(engine.index, "hunk_count", evicted)
    assert engine.hunks_page(diff_id, 0, 10) is None
    assert len(calls) == 2


def test_hunk_and_line_pages(repo: Path) -> None:
    rows = [f"r{i}" for i in range(1000)]
    f = _commit(repo, "p.txt", ("\n".join(rows) + "\n").encode())
    for i in (10, 300, 600, 900):
        rows[i] = f"R{i}"
    f.write_bytes(("\n".join(rows) + "\n").encode())
    s = engine.compute(_req(f))
    diff_id = s["diff_id"]

    first = engine.hunks_page(diff_id, 0, 2)
    rest = engine.hunks_page(diff_id, 2, 200)
    assert first is not None and rest is not None
    assert first["total"] == rest["total"] == 4
    hunks = first["hunks"] + rest["hunks"]
    assert [h["index"] for h in hunks] == [0, 1, 2, 3]
    assert hunks[1]["header"].startswith("@@ -298,7 +298,7 @@")
    assert hunks[1]["old_start"] == 298 and hunks[1]["old_lines"] == 7
    assert hunks[1]["patch"].split("\n")[0] == hunks[1]["header"]
    assert engine.hunks_page(diff_id, 50, 10) == {"hunks": [], "total": 4}

    # Across an index checkpoint (every 256 lines) and to the end.
    page = engine.lines_page(diff_id, "new", 250, 20)
    assert page is not None
    assert page["lines"] == [f"r{i}" for i in range(249, 269)]
    assert engine.lines_page(diff_id, "new", 999, 50)["lines"] == ["r998", "r999"]
    assert engine.lines_page(diff_id, "new", 2000, 5)["lines"] == []
    assert engine.lines_page(diff_id, "sideways", 1, 5) is None
    assert engine.lines_page("0" * 64, "new", 1, 5) is None


def test_a_repeat_request_is_a_cache_hit(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    first = engine.compute(_req(f))
    calls = MagicMock(side_effect=AssertionError("git diff ran again"))
    monkeypatch.setattr(engine, "_git_diff", calls)
    assert engine.compute(_req(f)) == first


def test_past_the_deadline_the_reason_is_timeout(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    past = -1.0  # an already-past deadline forces the timeout path, nothing waits
    monkeypatch.setattr(engine, "deadline_secs", lambda *_a, **_kw: past)  # flake-ok: past instant
    s = engine.compute(_req(f))
    assert (s["status"], s["reason"]) == ("error", "timeout")
    assert s["diff_id"] == "" or cache.entry(s["diff_id"]) is None


def test_a_large_base_is_copied_under_its_own_size_s_deadline(repo: Path, monkeypatch) -> None:
    # The first deadline is sized from the small working file. The committed
    # side is far larger, so its copy must run under the budget its own size
    # earns, read before its bytes are copied.
    f = _commit(repo, "a.txt", b"x" * 5000)
    f.write_bytes(b"y\n")

    def budget(size: int, redacted: bool = False, raw_bytes: bool = False) -> float:
        # 100 s per byte makes each copy's budget identify its side's size.
        return 100.0 * size

    monkeypatch.setattr(engine, "deadline_secs", budget)  # flake-ok: copies compare budgets
    real_run = files_mod.platform_compat.run_killing_tree_on_timeout
    waits: list[float] = []

    def bounded_run(*args, timeout, **kwargs):
        # Synthetic copy budgets must not become real child waits.
        timeout = min(timeout, FALLBACK_TIMEOUT_SECS)
        waits.append(timeout)
        return real_run(*args, timeout=timeout, **kwargs)

    monkeypatch.setattr(files_mod.platform_compat, "run_killing_tree_on_timeout", bounded_run)
    budgets: list[float] = []
    real_copy = sides._copy_fd

    def spy(src, dst, *, deadline, **kw):
        budgets.append(deadline - engine.time.monotonic())
        return real_copy(src, dst, deadline=deadline, **kw)

    monkeypatch.setattr(sides, "_copy_fd", spy)
    s = engine.compute(_req(f, size_hint=2))
    assert s["status"] == "modified", s
    # Both copies, the base's and then the small working file's, run under the
    # base's 500,000 s, never the 200 s the hint earns.
    assert len(budgets) >= 2 and min(budgets) > 100_000
    assert waits and max(waits) <= FALLBACK_TIMEOUT_SECS


def test_a_large_recorded_before_side_keeps_its_deadline_for_the_after_side(
    tmp_path: Path, monkeypatch
) -> None:
    from kiro_crew.dashboard import session_files

    store = tmp_path / "store"
    store.mkdir()
    before, after = store / "before", store / "after"
    before.write_bytes(b"x" * 5000)
    after.write_bytes(b"y")
    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot, path, *, state, change=None: (before, after, "ok"),
    )
    staging = tmp_path / "staging"
    staging.mkdir()
    # Monotonic time 1.0 is long past: only the before side's size earns time.
    past = 1.0

    def deadline_for(size: int) -> float:
        return float("inf") if size >= 5000 else past

    change = {"slot_key": "s", "path": "/x/a.txt", "state": object()}
    old, new = sides.stage_snapshot(  # flake-ok: a past instant, nothing waits on it
        change, staging, deadline=past, deadline_for=deadline_for
    )
    assert (old.size, new.size) == (5000, 1)


_POSIX_MODES = pytest.mark.skipif(os.name == "nt", reason="no executable bit on Windows")


@_POSIX_MODES
@pytest.mark.parametrize("base", ["head", "index"])
def test_an_executable_bit_change_alone_is_modified_not_clean(repo: Path, base: str) -> None:
    f = _commit(repo, "run.sh", b"echo hi\n")
    _git(repo, "config", "core.fileMode", "true")
    f.chmod(0o755)
    s = engine.compute(_req(f, base=base))
    assert s["status"] == "modified"
    assert (s["old"]["mode"], s["new"]["mode"]) == ("100644", "100755")
    assert s["stats"]["hunks"] == 0
    # The same bytes with the bit put back are clean, under a different cache entry.
    f.chmod(0o644)
    back = engine.compute(_req(f, base=base))
    assert back["status"] == "clean"
    assert back["diff_id"] != s["diff_id"]


@_POSIX_MODES
def test_a_repo_that_ignores_the_executable_bit_stays_clean(repo: Path) -> None:
    f = _commit(repo, "run.sh", b"echo hi\n")
    _git(repo, "config", "core.fileMode", "false")
    f.chmod(0o755)
    s = engine.compute(_req(f))
    assert s["status"] == "clean"
    assert "mode" not in s["old"] and "mode" not in s["new"]


@pytest.mark.skipif(os.name == "nt", reason="':' is not allowed in a Windows file name")
def test_a_file_named_like_a_stage_spec_diffs_against_its_own_index_copy(repo: Path) -> None:
    # ``:0:config.yml`` names stage 0 of ``config.yml``, so a file called
    # ``0:config.yml`` must be asked for with its stage spelled out.
    _commit(repo, "config.yml", b"other file\n")
    f = _commit(repo, "0:config.yml", b"mine\n")
    f.write_bytes(b"mine, edited\n")
    s = engine.compute(_req(f, base="index"))
    assert s["status"] == "modified"
    assert s["small"]["original"] == "mine\n"


def _drop_object(repo: Path, spec: str) -> None:
    """Delete the loose object *spec* names, as a partial clone that cannot fetch it has none."""
    oid = subprocess.run(
        ["git", "rev-parse", spec],
        cwd=repo,
        env=_fixture_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()
    loose = repo / ".git" / "objects" / oid[:2] / oid[2:]
    # Git writes loose objects read-only, and Windows refuses to delete a
    # read-only file.
    loose.chmod(stat.S_IWRITE | stat.S_IREAD)
    loose.unlink()


@pytest.mark.parametrize("missing", ["HEAD:sub/a.txt", "HEAD:sub", "HEAD"])
def test_a_base_git_cannot_read_is_unreadable_never_an_empty_side(repo: Path, missing: str) -> None:
    # A blob or a tree that is gone is no proof the file is absent: the diff
    # would show the whole working file as added and hide what changed.
    (repo / "sub").mkdir()
    f = _commit(repo, "sub/a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\nTWO\n")
    _drop_object(repo, missing)
    s = engine.compute(_req(f, base="head"))
    assert (s["status"], s["reason"]) == ("error", "unreadable")


@pytest.mark.parametrize("failing", ["--verify", "HEAD:new.txt"])
def test_a_git_probe_that_fails_is_never_proof_the_base_has_no_file(
    repo: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    # A failed revision probe is not "no commit yet", and a failed path probe is
    # not "no such file" when the tree lists it: neither draws the file as all added.
    f = _commit(repo, "new.txt", b"one\n")
    f.write_bytes(b"two\n")
    real = files_mod.platform_compat.run_killing_tree_on_timeout

    def failed_probe(argv, *a, **k):
        if "rev-parse" in argv and failing in argv:
            return subprocess.CompletedProcess(argv, 128, "", "fatal")
        return real(argv, *a, **k)

    monkeypatch.setattr(files_mod.platform_compat, "run_killing_tree_on_timeout", failed_probe)

    s = engine.compute(_req(f, base="head"))

    assert (s["status"], s["reason"]) == ("error", "unreadable")


@pytest.mark.parametrize(
    "mode", ["GIT_GLOB_PATHSPECS", "GIT_ICASE_PATHSPECS", "GIT_LITERAL_PATHSPECS"]
)
def test_a_pathspec_mode_in_the_gateways_env_changes_no_lookup(
    repo: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Each lookup sets its own exact match: an inherited mode must not refuse it
    # (glob, icase beside literal) or read its magic as a name (literal).
    _commit(repo, "a.txt", b"a\n")
    f = repo / "new.txt"
    f.write_bytes(b"n\n")
    monkeypatch.setenv(mode, "1")
    assert mode not in sides.git_env()
    assert engine.compute(_req(f, base="head"))["status"] == "untracked"


@pytest.mark.skipif(os.name == "nt", reason="':' is not allowed in a Windows file name")
def test_a_new_file_named_like_a_pathspec_is_untracked_not_another_files_copy(repo: Path) -> None:
    # As a pathspec ``:README.md`` names ``README.md``, whose tree entry would
    # read as proof this file is in the base.
    _commit(repo, "README.md", b"other file\n")
    f = repo / ":README.md"
    f.write_bytes(b"mine\n")
    assert engine.compute(_req(f, base="head"))["status"] == "untracked"


def test_an_index_git_cannot_read_is_no_proof_of_no_staged_copy(repo: Path) -> None:
    _commit(repo, "a.txt", b"one\n")
    (repo / ".git" / "index").write_bytes(b"not an index")
    r = sides.Repo(cwd=str(repo), rel="a.txt")
    deadline = engine.time.monotonic() + FALLBACK_TIMEOUT_SECS
    with pytest.raises(sides.DiffRefusal) as refused:
        sides._unmerged(  # flake-ok: a deadline FALLBACK_TIMEOUT_SECS away
            "a.txt", r, env=_fixture_git_env(), deadline=deadline
        )
    assert (refused.value.reason, refused.value.detail) == ("unreadable", "git_index_unreadable")


def test_a_base_blob_git_cannot_size_is_never_staged(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without its size the blob could be past the staging cap.
    f = _commit(repo, "a.txt", b"one\n")
    f.write_bytes(b"two\n")
    real = files_mod.platform_compat.run_killing_tree_on_timeout
    shown = []

    def killed_size(argv, *a, **k):
        if "cat-file" in argv and "-s" in argv:
            return subprocess.CompletedProcess(argv, -9, "", "")
        if "show" in argv:
            shown.append(argv)
        return real(argv, *a, **k)

    monkeypatch.setattr(files_mod.platform_compat, "run_killing_tree_on_timeout", killed_size)

    s = engine.compute(_req(f, base="head"))

    assert (s["status"], s["reason"]) == ("error", "unreadable")
    assert shown == []


def test_a_file_in_a_repository_with_no_commit_is_untracked(tmp_path: Path) -> None:
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    _git(unborn, "init", "-q")
    f = unborn / "a.txt"
    f.write_bytes(b"a\n")
    assert engine.compute(_req(f, base="head"))["status"] == "untracked"


def test_a_file_not_in_the_base_tree_is_still_untracked(repo: Path) -> None:
    _commit(repo, "a.txt", b"a\n")
    f = repo / "new.txt"
    f.write_bytes(b"n\n")
    assert engine.compute(_req(f, base="head"))["status"] == "untracked"


def test_an_index_base_for_a_file_mid_merge_is_base_missing_not_untracked(repo: Path) -> None:
    (repo / "sub").mkdir()
    f = _commit(repo, "sub/a.txt", b"base\n")
    _git(repo, "checkout", "-b", "other")
    f.write_bytes(b"other\n")
    _git(repo, "commit", "-am", "o")
    _git(repo, "checkout", "-")
    f.write_bytes(b"mine\n")
    _git(repo, "commit", "-am", "m")
    subprocess.run(
        ["git", "merge", "other"],
        cwd=repo,
        env=_fixture_git_env(),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    s = engine.compute(_req(f, base="index"))
    assert (s["status"], s["reason"], s.get("reason_detail")) == (
        "error",
        "base_missing",
        "unmerged",
    )
    # The other bases still compare the file as usual.
    assert engine.compute(_req(f, base="head"))["status"] == "modified"


@_POSIX_MODES
def test_the_mode_of_a_file_in_a_subfolder_is_read_from_the_top(repo: Path) -> None:
    (repo / "sub").mkdir()
    f = _commit(repo, "sub/run.sh", b"echo hi\n")
    f.chmod(0o755)
    for base in ("head", "index"):
        s = engine.compute(_req(f, base=base))
        assert (s["status"], s["old"].get("mode")) == ("modified", "100644"), base


def test_a_redaction_that_runs_out_of_time_is_timeout(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")

    def slow(*_a, **_k):
        raise redact_stream.RedactionTimeout()

    monkeypatch.setattr(redact_stream, "redact_file", slow)
    s = engine.compute(_req(f, redactor=redact))
    assert s["reason"] == "timeout"


def test_a_repo_named_filter_driver_is_refused_before_any_read(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    _git(repo, "config", "filter.planted.clean", "cat")
    opened = MagicMock(side_effect=AssertionError("working file opened"))
    monkeypatch.setattr(files_mod, "_open_checked_file", opened)

    s = engine.compute(_req(f))

    assert (s["status"], s["reason"]) == ("error", "unsafe_repo_driver")
    assert s["reason_detail"]
    # The refusal's action is Download, so the current file is still said to exist.
    assert (s["new"]["exists"], s["new"]["size"]) == (True, 2)
    assert s["old"]["exists"] is False


def test_a_refusal_before_staging_never_reports_a_link_as_the_current_file(tmp_path: Path) -> None:
    target = tmp_path / "t.txt"
    target.write_bytes(b"x")
    link = tmp_path / "l.txt"
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    link.symlink_to(target)
    assert engine._working_file_side(str(link)) is None
    assert engine._working_file_side(str(tmp_path / "gone.txt")) is None
    assert engine._working_file_side(str(target)).exists is True


def test_outside_a_repository_is_not_git(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    d = tmp_path / "plain"
    d.mkdir()
    f = d / "a.txt"
    f.write_text("x")
    s = engine.compute(_req(f))
    assert (s["status"], s["reason"]) == ("not_git", "not_git")


@pytest.mark.parametrize(
    "rev", ["--output=/tmp/x", "-p", "a..b", "HEAD:secret", "x y", "", "@{-1}\n"]
)
def test_an_option_shaped_or_odd_ref_is_refused(repo: Path, rev: str) -> None:
    _commit(repo, "a.txt", b"a\n")
    r = sides.Repo(cwd=str(repo), rel="a.txt")
    with pytest.raises(sides.DiffRefusal) as raised:
        env = sides.git_env()
        sides.resolve_ref(rev, r, env=env, deadline=1e18)  # flake-ok: no deadline
    assert raised.value.reason == "base_missing"


def test_a_ref_base_diffs_against_that_commit(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"v1\n")
    _git(repo, "tag", "first")
    f.write_bytes(b"v2\n")
    _git(repo, "commit", "-am", "two")
    f.write_bytes(b"v3\n")

    s = engine.compute(_req(f, base="ref:first"))
    assert s["small"] == {"original": "v1\n", "current": "v3\n"}
    bad = engine.compute(_req(f, base="ref:--output=/tmp/pwn"))
    assert bad["reason"] == "base_missing"
    unknown = engine.compute(_req(f, base="ref:no-such-tag"))
    assert unknown["reason"] == "base_missing"
    # The viewer picks its sentence by this code: a name nothing answers to is
    # not a commit that lacks the file.
    assert unknown["reason_detail"] == "unknown_ref"
    assert bad["reason_detail"] == "invalid_ref"


def test_a_non_ascii_branch_name_is_a_base(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"v1\n")
    _git(repo, "branch", "feature/café")
    f.write_bytes(b"v2\n")

    s = engine.compute(_req(f, base="ref:feature/café"))

    assert s.get("reason") is None, s
    assert s["small"] == {"original": "v1\n", "current": "v2\n"}
    for bad in ("ref:main:a.txt", "ref:a b", "ref:-x", "ref:a..b"):
        assert engine.compute(_req(f, base=bad))["reason"] == "base_missing", bad


def test_the_index_base_diffs_against_the_staged_copy(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"v1\n")
    f.write_bytes(b"v2\n")
    _git(repo, "add", "a.txt")
    f.write_bytes(b"v3\n")
    s = engine.compute(_req(f, base="index"))
    assert s["small"] == {"original": "v2\n", "current": "v3\n"}


def test_a_link_swapped_in_after_the_check_is_refused(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    denied = files_mod._OpenDenied("symlink_refused", str(f))
    monkeypatch.setattr(files_mod, "_open_checked_file", lambda *a, **k: denied)
    s = engine.compute(_req(f))
    assert (s["reason"], s["reason_detail"]) == ("unreadable", "symlink_refused")


def test_a_stalled_path_resolver_is_a_retryable_refusal_not_an_internal_error(
    repo: Path, monkeypatch, caplog
) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")

    def stalled(*args, **kwargs):
        raise files_mod._PathProbeBusy("resolver saturated")

    monkeypatch.setattr(files_mod, "_open_checked_file", stalled)
    with caplog.at_level("WARNING"):
        s = engine.compute(_req(f))
    assert (s["reason"], s["reason_detail"]) == ("unreadable", "path_probe_busy")
    assert "Traceback" not in caplog.text


def test_a_real_symlink_is_never_followed_by_the_open(repo: Path) -> None:
    target = _commit(repo, "t.txt", b"t\n")
    link = repo / "l.txt"
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    link.symlink_to(target)
    # The no-follow open the working side is read through refuses a link it is handed.
    with pytest.raises(OSError):
        files_mod._open_rb_nofollow(str(link))


def test_a_sensitive_path_is_refused_with_403(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    monkeypatch.setattr(files_mod, "is_sensitive_path", lambda p: True)
    s = engine.compute(_req(f))
    assert (s["reason"], s.get("_http_status")) == ("unreadable", 403)


def test_a_failed_normalize_never_reaches_git(repo: Path, monkeypatch) -> None:
    from kiro_crew.dashboard.file_diff import formats

    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    seen: list[Path] = []

    def fail(kind, view, src, dst, *, deadline, cell_redactor=None, checksum_key=None):
        dst.write_text("partial")
        seen.append(dst)
        return formats.NormalizeResult(ok=False, reason="unsupported")

    monkeypatch.setattr(formats, "normalize_to_file", fail)
    monkeypatch.setattr(engine, "_git_diff", MagicMock(side_effect=AssertionError("diffed")))
    s = engine.compute(_req(f))
    assert s["reason"] == "unsupported"
    assert seen and not seen[0].exists()


def test_the_owner_off_audience_runs_no_redaction(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"token " + github_classic(seed=901).encode() + b"\n")
    spy = MagicMock(side_effect=AssertionError("redaction ran"))
    monkeypatch.setattr(redact_stream, "redact_file", spy)
    s = engine.compute(_req(f, redactor=None))
    spy.assert_not_called()
    assert s["redacted"] is False
    assert github_classic(seed=901) in s["small"]["current"]


@pytest.mark.parametrize("name, view", [("a.txt", None), ("a.db", "hex"), ("a.png", None)])
def test_the_owner_off_audience_runs_no_credential_scan(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str, view: str | None
) -> None:
    # With the switch off nothing reads the sides for credentials: no redaction
    # pass and no detector, on a text, a byte view or a media diff.
    from kiro_crew.platform import context as platform_context
    from kiro_crew.security import exfil

    secret = github_classic(seed=910).encode()
    old = _PNG if name.endswith(".png") else b"\x00\x01head\n"
    f = _commit(repo, name, old)
    f.write_bytes(old + b"token " + secret + b"\n" + "K\0E\0Y".encode())
    ran = MagicMock(side_effect=AssertionError("a credential scan ran"))
    for owner, attr in (
        (redact_stream, "redact_file"),
        (redact_stream, "redact_bytes_file"),
        (exfil, "refuses"),
        (platform_context, "binary_content_is_flagged"),
        (platform_context, "wide_content_is_flagged"),
    ):
        monkeypatch.setattr(owner, attr, ran)

    s = engine.compute(_req(f, redactor=None, **({"view": view} if view else {})))

    ran.assert_not_called()
    assert s["redacted"] is False and s.get("reason") is None, s


def test_a_non_owner_audience_is_redacted_whole_across_a_chunk_boundary(
    repo: Path, monkeypatch
) -> None:
    secret = github_classic(seed=902)
    pad = "a" * 1000 + " "
    f = _commit(repo, "a.txt", (pad + "x\n").encode())
    f.write_bytes((pad + secret + "\n").encode())
    real = redact_stream.redact_file
    # Chunks of 1010 characters put the chunk edge inside the token.
    monkeypatch.setattr(
        redact_stream,
        "redact_file",
        lambda src, dst, redactor, *, deadline: real(  # flake-ok: forwards the deadline
            src, dst, redactor, deadline=deadline, chunk_chars=1010
        ),
    )

    s = engine.compute(_req(f, redactor=redact))

    assert s["redacted"] is True
    assert s["redacted_count"] == 1  # the one token the pass replaced
    served = repr(s) + repr(engine.hunks_page(s["diff_id"], 0, 10))
    for i in range(len(secret) - 8):
        assert secret[i : i + 8] not in served
    assert "[REDACTED" in s["small"]["current"]


def _hex_dump_bytes(diff_id: str) -> bytes:
    """The bytes the added lines of a hex diff spell out, rows joined in order."""
    page = engine.hunks_page(diff_id, 0, 50)
    rows = [
        line[1:].split("  ")[1]
        for h in page["hunks"]
        for line in h["patch"].splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    return bytes.fromhex(" ".join(rows))


def test_a_hex_view_masks_a_plaintext_credential_inside_a_binary_file(repo: Path) -> None:
    # A binary file holding a token: the hex dump spreads it over digits and a
    # split ASCII column, so the credential pass must run on the bytes first.
    secret = github_classic(seed=904)
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.db", head + b"\n")
    f.write_bytes(head + b"Authorization: token " + secret.encode() + b"\n\xff\xfe")

    s = engine.compute(_req(f, redactor=redact, view="hex"))

    assert s["view"] == "hex" and s["redacted"] is True
    shown = _hex_dump_bytes(s["diff_id"])
    for i in range(len(secret) - 8):
        assert secret[i : i + 8].encode() not in shown
    assert b"[REDA" in shown
    assert shown.endswith(b"\n\xff\xfe")  # the bytes around the mask are kept


def test_a_hex_view_refuses_a_utf16_credential_inside_a_binary_file(repo: Path) -> None:
    # A UTF-16LE string reads as characters split by NUL bytes, which the
    # Latin-1 byte pass cannot match: the side is refused instead of dumped.
    secret = github_classic(seed=907)
    head = b"\x00\x01\x02BIN" + bytes(range(7, 40))
    f = _commit(repo, "a.exe", head + b"\n")
    wide = f"Authorization: token {secret}".encode("utf-16-le")
    f.write_bytes(head + wide + b"\n")

    s = engine.compute(_req(f, redactor=redact, view="hex"))

    assert (s["status"], s.get("reason"), s.get("reason_detail")) == (
        "error",
        "unsupported",
        "wide_credential_detected",
    ), s
    owner = engine.compute(_req(f, redactor=None, view="hex"))
    assert owner["redacted"] is False and owner.get("reason") is None
    assert _hex_dump_bytes(owner["diff_id"]).endswith(wide + b"\n")


def test_the_owner_off_hex_view_shows_the_bytes_unchanged(repo: Path) -> None:
    secret = github_classic(seed=905)
    f = _commit(repo, "a.db", b"\x00\x01head\n")
    body = b"\x00\x01head\ntoken " + secret.encode() + b"\n"
    f.write_bytes(body)
    s = engine.compute(_req(f, redactor=None, view="hex"))
    assert s["redacted"] is False
    assert _hex_dump_bytes(s["diff_id"]) == body


_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(17)


def test_a_redacted_media_diff_refuses_a_text_side_under_a_media_name(repo: Path) -> None:
    # The kind comes from the new side; the old side is text with a credential,
    # which ``/blob`` would serve as it is.
    secret = github_classic(seed=906)
    f = _commit(repo, "notes.png", f'db_password = "{secret}"\n'.encode())
    f.write_bytes(_PNG)

    s = engine.compute(_req(f, redactor=redact))

    assert (s["status"], s["reason"]) == ("error", "unsupported")
    assert s["reason_detail"] == "media_kind_mismatch"
    assert engine.media_side(s["diff_id"], "old") is None


def test_a_redacted_media_diff_refuses_a_side_carrying_a_credential(repo: Path) -> None:
    secret = github_classic(seed=907)
    f = _commit(repo, "a.png", _PNG)
    f.write_bytes(_PNG + b"tEXtComment\x00token " + secret.encode())
    s = engine.compute(_req(f, redactor=redact))
    assert (s["status"], s["reason"]) == ("error", "unsupported")
    assert engine.media_side(s["diff_id"], "new") is None


def _long_jwt(seed: int) -> str:
    import base64
    import json

    from kiro_crew.testing.synthetic_credentials import synth

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = b64(json.dumps({"sub": "u", "claims": synth(1100, seed=seed)}).encode())
    signature = synth(342, alphabet=string.ascii_letters + string.digits + "-_", seed=seed + 1)
    return f"{header}.{payload}.{signature}"


@pytest.mark.parametrize("spelling", ["plain", "utf-16", "zero-width"])
def test_a_redacted_media_diff_refuses_a_credential_longer_than_the_scan_overlap(
    repo: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    # Scaled down: a 16 KiB step with a 256-byte overlap, and a JWT of about 1.9 K
    # characters (7.5 KB with an invisible character between each) that starts
    # 1,000 bytes before the first step's edge. A fixed overlap leaves neither
    # step holding the whole token. The padding before it is spaces, so the
    # carried run starts where the token does.
    monkeypatch.setattr(engine, "_MEDIA_SCAN_CHUNK", 16384)
    monkeypatch.setattr(engine, "_MEDIA_SCAN_OVERLAP", 256)
    token = _long_jwt(seed=909)
    body = {
        "plain": token.encode(),
        "utf-16": token.encode("utf-16-le"),
        # An invisible character between every character, which the detectors read past.
        "zero-width": "\u200b".join(token).encode(),
    }[spelling]
    head = _PNG + b"tEXtComment\x00"
    pad = 16384 - 1000 - len(head)
    f = _commit(repo, "a.png", _PNG)
    f.write_bytes(head + b" " * pad + body + b" " * 64)

    s = engine.compute(_req(f, redactor=redact))

    assert (s["status"], s["reason"], s["reason_detail"]) == (
        "error",
        "unsupported",
        "media_credential_detected",
    ), s
    assert engine.media_side(s["diff_id"], "new") is None


def test_the_scan_carry_keeps_a_whole_run_and_no_more_than_one_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine, "_MEDIA_SCAN_CHUNK", 64)
    monkeypatch.setattr(engine, "_MEDIA_SCAN_OVERLAP", 8)
    breaks, char_breaks = engine._RUN_BREAK_BYTES, engine._RUN_BREAK_CHARS
    assert engine._carry(b" " * 40 + b"A" * 30, breaks) == b"A" * 30
    assert (
        engine._carry(b" " * 40 + b"A\xe2\x80\x8bB\x00C" * 6, breaks) == b"A\xe2\x80\x8bB\x00C" * 6
    )
    assert engine._carry(b"A" * 40 + b"!" * 30, breaks) == b"!" * 8
    assert engine._carry(b"A" * 200, breaks) == b"A" * 64
    assert engine._carry("x !" + "k\u200b" * 10, char_breaks) == "k\u200b" * 10


def _flate_pdf(text: str) -> bytes:
    import zlib

    from pdf_test_helpers import make_pdf

    stream = ("BT /F1 12 Tf 72 700 Td (%s) Tj ET" % text).encode("ascii")
    return make_pdf(zlib.compress(stream), compressed=True)


def test_a_redacted_pdf_media_diff_refuses_a_credential_in_compressed_text(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.pdf_extract import pdfplumber_available

    if not pdfplumber_available():
        pytest.skip("pdfplumber is not installed")
    # Each side starts the extractor child (an interpreter and pdfplumber), which takes
    # seconds on a cold Windows runner: the diff's own deadline is not what this tests.
    monkeypatch.setattr(engine, "DEADLINE_BASE_SECS", FALLBACK_TIMEOUT_SECS)
    # The token sits in a Flate stream: no byte scan reads it, the renderer shows it.
    secret = github_classic(seed=908)
    f = _commit(repo, "a.pdf", _flate_pdf("Quarterly notes"))
    f.write_bytes(_flate_pdf("token " + secret))

    s = engine.compute(_req(f, redactor=redact, view="media"))

    assert (s["status"], s["reason"], s["reason_detail"]) == (
        "error",
        "unsupported",
        "media_credential_detected",
    )
    assert engine.media_side(s["diff_id"], "new") is None
    owner = engine.compute(_req(f, redactor=None, view="media"))
    assert owner["view"] == "media" and engine.media_side(owner["diff_id"], "new") is not None


def test_a_clean_pdf_media_diff_is_served_to_a_redacted_audience(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.pdf_extract import pdfplumber_available

    if not pdfplumber_available():
        pytest.skip("pdfplumber is not installed")
    # A cold extractor child, see above.
    monkeypatch.setattr(engine, "DEADLINE_BASE_SECS", FALLBACK_TIMEOUT_SECS)
    f = _commit(repo, "a.pdf", _flate_pdf("Quarterly notes"))
    f.write_bytes(_flate_pdf("Quarterly notes, revised"))
    s = engine.compute(_req(f, redactor=redact, view="media"))
    assert s["view"] == "media" and s["status"] == "modified"


def test_two_media_files_with_the_same_bytes_keep_their_own_names(repo: Path) -> None:
    """``/blob`` answers with the entry's name, so the name is part of a media key."""
    bare = _commit(repo, "preview", _PNG)
    named = _commit(repo, "preview.png", _PNG)
    for f in (bare, named):
        f.write_bytes(_PNG + b"IDAT")

    first = engine.compute(_req(bare, view="media"))
    second = engine.compute(_req(named, view="media"))

    assert first["view"] == second["view"] == "media"
    assert first["diff_id"] != second["diff_id"]
    assert engine.media_side(first["diff_id"], "new").name == "preview"
    assert engine.media_side(second["diff_id"], "new").name == "preview.png"


def test_an_empty_side_does_not_refuse_a_redacted_media_diff(repo: Path) -> None:
    # An empty side is the empty text, so it has no kind to mismatch.
    f = _commit(repo, "logo.png", b"")
    f.write_bytes(_PNG)
    s = engine.compute(_req(f, redactor=redact))
    assert s["view"] == "media" and s["status"] == "modified"


def test_clean_media_is_served_to_a_redacted_audience_and_anything_to_the_owner(repo: Path) -> None:
    f = _commit(repo, "a.png", _PNG)
    f.write_bytes(_PNG + b"\x00more")
    masked = engine.compute(_req(f, redactor=redact))
    assert masked["view"] == "media" and masked["status"] == "modified"
    assert engine.media_side(masked["diff_id"], "new") is not None
    g = _commit(repo, "notes.png", b'db_password = "x"\n')
    g.write_bytes(_PNG)
    owner = engine.compute(_req(g, redactor=None))
    assert owner["view"] == "media" and engine.media_side(owner["diff_id"], "old") is not None


def test_the_stream_redactor_masks_a_token_split_by_any_chunk_edge(tmp_path: Path) -> None:
    secret = github_classic(seed=903)
    text = "head line\n" + "pad " * 50 + secret + " tail\n"
    src, dst = tmp_path / "s", tmp_path / "d"
    src.write_text(text)
    start = text.index(secret)
    for edge in range(start + 1, start + len(secret)):
        # A deadline far ahead on the monotonic clock: the pass never times out here.
        far = 1e18
        opts = {"deadline": far, "chunk_chars": edge}
        redact_stream.redact_file(src, dst, redact, **opts)
        out = dst.read_text()
        assert secret[:12] not in out and secret[-12:] not in out, edge
        assert out == redact(text)


def test_the_redaction_mode_keys_the_cache(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    raw = engine.compute(_req(f))
    masked = engine.compute(_req(f, redactor=redact))
    assert raw["diff_id"] != masked["diff_id"]
    assert engine.entry_mode(raw["diff_id"]) == engine.REDACTION_NONE
    assert engine.entry_mode(masked["diff_id"]) == engine.REDACTION_CREDENTIALS


def test_a_snapshot_base_with_no_whole_sides_is_base_missing(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.dashboard import session_files

    calls: list[tuple] = []

    def no_snapshot(slot_key, path, *, state, change=None):
        calls.append((slot_key, path, state, change))
        return None, None, "no_snapshot"

    monkeypatch.setattr(session_files, "snapshot_sides", no_snapshot)
    # The record the job was admitted for is the one read, never a later edit.
    record = {"path": str(tmp_path / "a.txt"), "before": "a", "after": "b"}
    located = {
        "slot_key": "slot-1",
        "path": str(tmp_path / "a.txt"),
        "state": "STATE",
        "change": record,
    }
    s = engine.compute(_req(tmp_path / "a.txt", base="snapshot", change=located))
    assert (s["reason"], s["reason_detail"]) == ("base_missing", "no_snapshot")
    assert calls == [("slot-1", str(tmp_path / "a.txt"), "STATE", record)]


def test_a_snapshot_base_reads_the_sides_the_helper_names(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.dashboard import session_files

    before = tmp_path / "stored-before"
    before.write_text("old body\n")
    after = tmp_path / "stored-after"
    after.write_text("new body\n")
    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: (before, after, "ok"),
    )
    located = {"slot_key": "s", "path": str(tmp_path / "a.txt"), "state": None}
    s = engine.compute(_req(tmp_path / "a.txt", base="snapshot", change=located))
    assert s["status"] == "modified"
    assert s["small"] == {"original": "old body\n", "current": "new body\n"}

    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: (None, None, "snapshot_expired"),
    )
    located = {"slot_key": "s", "path": str(tmp_path / "b.txt"), "state": None}
    assert engine.compute(_req(tmp_path / "b.txt", base="snapshot", change=located))["reason"] == (
        "snapshot_expired"
    )


def test_stored_sides_with_equal_masked_bytes_but_two_capture_ids_are_modified_not_clean(
    tmp_path: Path, monkeypatch
) -> None:
    # A rotated credential: capture-time redaction stores the same masked bytes
    # for both sides, but each capture id is made of the text before masking.
    from kiro_crew.dashboard import session_files

    store = tmp_path / "store"
    store.mkdir()
    before = store / ("a" * 64)
    after = store / ("b" * 64)
    before.write_text("token = [REDACTED]\n")
    after.write_text("token = [REDACTED]\n")
    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: (before, after, "ok"),
    )
    located = {"slot_key": "s", "path": str(tmp_path / "t.txt"), "state": None}
    s = engine.compute(_req(tmp_path / "t.txt", base="snapshot", change=located))
    assert s["status"] == "modified"
    assert s["stats"]["hunks"] == 0

    # One capture id on both sides is an edit that changed nothing: clean.
    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: (before, before, "ok"),
    )
    same = engine.compute(_req(tmp_path / "t2.txt", base="snapshot", change=located))
    assert same["status"] == "clean"


def test_an_equal_inline_pair_that_holds_a_mask_is_modified_and_one_without_is_clean(
    tmp_path: Path, monkeypatch
) -> None:
    # The record keeps only the masked text: equal masks cannot show the file is unedited.
    from kiro_crew.dashboard import session_files

    located = {"slot_key": "s", "path": str(tmp_path / "m.txt"), "state": None}
    masked = "token = [REDACTED: credential]\n"
    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: (masked, masked, "ok"),
    )
    assert engine.compute(_req(tmp_path / "m.txt", base="snapshot", change=located))["status"] == (
        "modified"
    )

    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: ("a\n", "a\n", "ok"),
    )
    plain = {"slot_key": "s", "path": str(tmp_path / "p.txt"), "state": None}
    assert engine.compute(_req(tmp_path / "p.txt", base="snapshot", change=plain))["status"] == (
        "clean"
    )


def test_a_snapshot_base_diffs_a_whole_inline_pair_given_as_text(
    tmp_path: Path, monkeypatch
) -> None:
    from kiro_crew.dashboard import session_files

    monkeypatch.setattr(
        session_files,
        "snapshot_sides",
        lambda slot_key, path, *, state, change=None: ("a\n", "b\n", "ok"),
    )
    located = {"slot_key": "s", "path": str(tmp_path / "c.txt"), "state": None}
    s = engine.compute(_req(tmp_path / "c.txt", base="snapshot", change=located))
    assert s["status"] == "modified"
    assert s["small"] == {"original": "a\n", "current": "b\n"}


def test_a_side_over_the_hard_cap_is_too_large_unread(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"0123456789\n")
    f.write_bytes(b"abcdefghij\n")
    monkeypatch.setattr(sides, "HARD_CAP_BYTES", 4)
    s = engine.compute(_req(f))
    assert s["reason"] == "too_large"
    assert s["new"]["size"] == 11 and "sha256" not in s["new"]
    assert cache.entry(s["diff_id"]) is None


def test_a_file_that_grows_past_the_cap_while_copied_keeps_no_copy(
    tmp_path: Path, monkeypatch
) -> None:
    # The size read at open is under the cap; the bytes read are not (a log
    # still being written). The copy stops being kept at the cap, not after.
    monkeypatch.setattr(sides, "HARD_CAP_BYTES", 8)
    monkeypatch.setattr(sides, "_COPY_CHUNK", 4)
    written: list[int] = []
    real_open_write = sides.safe_open.open_write

    def tracking_open_write(path, *args, **kwargs):
        fh = real_open_write(path, *args, **kwargs)
        real_write = fh.write

        def write(data):
            written.append(len(data))
            return real_write(data)

        fh.write = write
        return fh

    monkeypatch.setattr(sides.safe_open, "open_write", tracking_open_write)
    src = io.BytesIO(b"x" * 40)
    dst = tmp_path / "new.raw"
    copied = sides._copy_fd(src, dst, deadline=math.inf)  # flake-ok: infinite deadline
    assert sum(written) <= 8 and not dst.exists()
    # The read stops at the first chunk past the cap: 3 chunks of 4, not all 40 bytes.
    assert copied == (12, "", True)


def test_a_file_over_the_cap_at_open_is_never_read(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sides, "HARD_CAP_BYTES", 4)
    f = tmp_path / "big.bin"
    f.write_bytes(b"x" * 11)

    def no_copy(*_args, **_kwargs):
        raise AssertionError("an over-cap file must not be copied or hashed")

    monkeypatch.setattr(sides, "_copy_fd", no_copy)
    forever = math.inf
    side = sides.stage_working(
        str(f), tmp_path / "out.raw", deadline=forever
    )  # flake-ok: no deadline
    assert (side.over_cap, side.size, side.sha256, side.raw) == (True, 11, "", None)


def test_a_file_that_grows_past_the_cap_reports_its_size_not_the_bytes_read(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(sides, "HARD_CAP_BYTES", 8)
    f = tmp_path / "log.txt"
    f.write_bytes(b"x" * 6)
    real_copy = sides._copy_fd

    def grow_then_copy(src, dst, *, deadline, **kw):
        with open(f, "ab") as out:
            out.write(b"y" * 94)
        return real_copy(src, dst, deadline=deadline, **kw)

    monkeypatch.setattr(sides, "_copy_fd", grow_then_copy)
    monkeypatch.setattr(sides, "_COPY_CHUNK", 4)
    forever = math.inf
    side = sides.stage_working(
        str(f), tmp_path / "out.raw", deadline=forever
    )  # flake-ok: no deadline
    assert (side.over_cap, side.size, side.sha256, side.raw) == (True, 100, "", None)


def test_eviction_drops_the_least_recently_read_first(repo: Path) -> None:
    ids = []
    for i in range(3):
        f = _commit(repo, f"f{i}.txt", b"a\n")
        f.write_bytes(b"b%d\n" % i)
        ids.append(engine.compute(_req(f))["diff_id"])
    import os

    for n, diff_id in enumerate(ids):
        os.utime(cache.root() / diff_id, (1000 + n, 1000 + n))
    one = sum(p.stat().st_size for p in (cache.root() / ids[2]).iterdir())
    cache.evict(keep=ids[2], budget=one * 2)
    assert cache.entry(ids[0]) is None
    assert cache.entry(ids[2]) is not None


def test_a_publish_and_its_trim_are_one_step_no_other_worker_enters(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two workers that finish together would each measure the cache with the other's
    # entry in it and each delete the other's: both diffs would expire. A worker holds
    # the cache lock from its publish to the end of its trim.
    f = _commit(repo, "f.txt", b"a\n")
    f.write_bytes(b"b\n")
    summary = engine.compute(_req(f))
    entry = cache.root() / summary["diff_id"]
    staging = cache.new_staging()
    shutil.copytree(entry, staging, dirs_exist_ok=True)
    shutil.rmtree(entry)
    inside, release = threading.Event(), threading.Event()
    real_evict = cache.evict

    def held_evict(**kwargs):
        inside.set()
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        return real_evict(**kwargs)

    monkeypatch.setattr(cache, "evict", held_evict)
    worker = threading.Thread(
        target=cache.publish_and_fit,
        args=(staging, summary["diff_id"]),
        kwargs={"budget": 10**9},
    )
    worker.start()
    try:
        assert inside.wait(FALLBACK_TIMEOUT_SECS)
        taken: list[bool] = []

        def try_lock() -> None:
            got = cache._PUBLISH_LOCK.acquire(blocking=False)
            taken.append(got)
            if got:
                cache._PUBLISH_LOCK.release()

        probe = threading.Thread(target=try_lock)
        probe.start()
        probe.join(FALLBACK_TIMEOUT_SECS)
        assert taken == [False]  # the entry is published and the trim is not done: the lock is held
    finally:
        release.set()
        worker.join(FALLBACK_TIMEOUT_SECS)
    assert cache.entry(summary["diff_id"]) is not None


def test_a_summary_carries_no_digest_of_the_raw_bytes(repo: Path) -> None:
    f = _commit(repo, "a.txt", b"password = hunter2\n")
    f.write_bytes(b"password = hunter3\n")

    s = engine.compute(_req(f, redactor=redact))

    assert "sha256" not in s["old"] and "sha256" not in s["new"]
    assert s["same_bytes"] is False
    assert engine.compute(_req(_commit(repo, "b.txt", b"same\n")))["same_bytes"] is True


def test_a_clean_crlf_checkout_is_clean_not_modified(repo: Path) -> None:
    # `text eol=crlf` checks the file out with CRLF while HEAD holds LF: git finds it clean.
    _commit(repo, ".gitattributes", b"*.txt text eol=crlf\n")
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")

    assert engine.compute(_req(f))["status"] == "clean"

    f.write_bytes(b"one\r\nTWO\r\n")  # a real edit is still a change
    assert engine.compute(_req(f))["status"] == "modified"


def test_a_clean_working_tree_encoded_file_is_clean_not_modified(repo: Path) -> None:
    # `working-tree-encoding` keeps UTF-16LE on disk while HEAD holds the UTF-8 blob.
    _commit(repo, ".gitattributes", b"*.ps1 working-tree-encoding=UTF-16LE\n")
    f = _commit(repo, "run.ps1", "caf\u00e9\n".encode("utf-16-le"))

    assert engine.compute(_req(f))["status"] == "clean"

    f.write_bytes("caf\u00e9!\n".encode("utf-16-le"))  # a real edit is still a change
    assert engine.compute(_req(f))["status"] == "modified"

    f.write_bytes(b"\xff\xfe\xfe")  # bytes the codec cannot decode stay a change
    assert engine.compute(_req(f))["status"] == "modified"


def test_only_unicode_encodings_with_a_byte_order_are_working_tree_codecs() -> None:
    assert sides._text_encoding("UTF-16LE") == "utf-16-le"
    assert sides._text_encoding("utf-32be") == "utf-32-be"
    for name in ("SHIFT_JIS", "UTF-7", "UTF-16LE-BOM", "zlib", "no-such-codec"):
        assert sides._text_encoding(name) is None


def _digest(path: Path, **kw) -> str | None:
    return sides._converted_sha256(path, deadline=math.inf, **kw)  # flake-ok: no deadline


def test_a_decoded_digest_reads_across_chunk_edges_and_stops_on_a_bad_tail(tmp_path: Path) -> None:
    # A one-character prefix puts a surrogate pair across the 1 MiB read edge.
    text = "a" + "\U0001f600" * 300_000
    f = tmp_path / "wide.txt"
    f.write_bytes(text.encode("utf-16-le"))
    want = hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert _digest(f, fold=False, encoding="utf-16-le") == want
    f.write_bytes(b"\xff")  # half a character at the end
    assert _digest(f, fold=False, encoding="utf-16-le") is None


def test_a_forced_text_rule_folds_crlf_and_keeps_a_nul_or_a_lone_cr(tmp_path: Path) -> None:
    f = tmp_path / "mixed.txt"
    f.write_bytes(b"a\r\nb\x00\rc\r\n")
    assert _digest(f) == hashlib.sha256(b"a\nb\x00\rc\n").hexdigest()
    # Git's own detection (text=auto, core.autocrlf) takes such a file for binary.
    assert _digest(f, auto=True) is None
    f.write_bytes(b"a\r\nb\r")  # a lone CR at the end is data under a forced rule
    assert _digest(f) == hashlib.sha256(b"a\nb\r").hexdigest()


def test_a_real_edit_below_the_repository_root_is_not_taken_for_clean(repo: Path) -> None:
    (repo / "sub").mkdir()
    _commit(repo, ".gitattributes", b"*.txt text eol=crlf\n")
    f = _commit(repo, "sub/a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")
    assert engine.compute(_req(f))["status"] == "clean"
    f.write_bytes(b"one\r\nTWO\r\n")
    assert engine.compute(_req(f))["status"] == "modified"
    _git(repo, "update-index", "--assume-unchanged", "sub/a.txt")  # an index hint hides nothing
    assert engine.compute(_req(f, base="index"))["status"] == "modified"


def test_an_eol_attribute_alone_makes_a_crlf_checkout_clean(repo: Path) -> None:
    _commit(repo, ".gitattributes", b"*.bat eol=crlf\n")  # no `text`: the eol rule decides
    f = _commit(repo, "run.bat", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")

    assert engine.compute(_req(f))["status"] == "clean"


def test_text_auto_with_an_eol_rule_makes_a_crlf_checkout_clean_for_text_only(repo: Path) -> None:
    # `* text=auto eol=crlf` is the common spelling: git checks text out with CRLF.
    _commit(repo, ".gitattributes", b"* text=auto eol=crlf\n")
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")
    assert engine.compute(_req(f))["status"] == "clean"

    f.write_bytes(b"one\r\nTWO\r\n")  # a real edit is still a change
    assert engine.compute(_req(f))["status"] == "modified"

    # A file git would take for binary (a NUL, or a lone carriage return) is not converted.
    g = _commit(repo, "b.txt", b"one\0\ntwo\n")
    g.write_bytes(b"one\0\r\ntwo\r\n")
    assert engine.compute(_req(g))["status"] == "modified"
    h = _commit(repo, "c.txt", b"one\ntwo\n")
    h.write_bytes(b"one\r\ntwo\rthree\r\n")
    assert engine.compute(_req(h))["status"] == "modified"
    # A final DOS end-of-file mark is not counted as a control byte, as in git.
    eof = _commit(repo, "e.txt", b"hello\n\x1a")
    eof.write_bytes(b"hello\r\n\x1a")
    assert engine.compute(_req(eof))["status"] == "clean"
    # Mostly control bytes, with no NUL and no lone CR: git's detection takes it for binary.
    record = b"\x01\x02" * 40
    k = _commit(repo, "d.txt", record + b"\n" + record + b"\n")
    k.write_bytes(record + b"\r\n" + record + b"\r\n")
    assert engine.compute(_req(k))["status"] == "modified"


def test_a_file_a_recorded_edit_emptied_still_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A record spells an emptied file, a deleted one and an unreadable one all as an empty
    # `after`; only the marker (from the turn's `after_read`) says the file was there. A side
    # that does not exist would hide the editor link of a file that is still there.
    from kiro_crew.dashboard import session_files

    answers = {
        "emptied": ("a\n", session_files.EXISTING_EMPTY, "ok"),
        "deleted": ("a\n", "", "ok"),
        "missing": ("a\n", None, "ok"),
    }
    for case, answer in answers.items():
        monkeypatch.setattr(session_files, "snapshot_sides", lambda *a, _x=answer, **k: _x)
        staging = tmp_path / case
        staging.mkdir()
        old, new = sides.stage_snapshot(
            {"state": None},
            staging,
            deadline=math.inf,  # flake-ok: infinite deadline
        )
        assert old.exists and (new.exists, new.size) == (case == "emptied", 0)


def test_a_file_git_ignores_is_no_addition_but_an_untracked_one_is(repo: Path) -> None:
    # `git status` lists no change for an ignored log that is not in HEAD, so the paged
    # view does not draw all of it as added; an untracked file that is not ignored still is.
    tracked = _commit(repo, "kept.log", b"a\n")  # tracked before the pattern exists
    (repo / ".gitignore").write_text("*.log\nnotes.cfg\n", encoding="utf-8")
    ignored = repo / "run.log"
    ignored.write_text("one\ntwo\n", encoding="utf-8")
    other = repo / "notes.txt"
    other.write_text("one\ntwo\n", encoding="utf-8")

    summary = engine.compute(_req(ignored))
    assert summary["status"] == "clean" and summary["stats"]["additions"] == 0
    assert engine.compute(_req(other))["status"] == "untracked"
    # A file git tracks is never ignored, whatever the patterns say.
    tracked.write_bytes(b"b\n")
    assert engine.compute(_req(tracked))["status"] == "modified"
    # A name that starts with a colon is a file, not pathspec magic for the ignored `notes.cfg`.
    if os.name != "nt":  # Windows has no colon in a file name
        colon = repo / ":notes.cfg"
        colon.write_text("one\n", encoding="utf-8")
        assert engine.compute(_req(colon))["status"] == "untracked"


def test_text_auto_alone_reads_crlf_as_clean_as_git_does(repo: Path) -> None:
    # git reads a text file in with its CRLF folded to LF whatever the checkout ending is.
    _commit(repo, ".gitattributes", b"* text=auto\n")
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    f.write_bytes(b"one\r\ntwo\r\n")
    assert engine.compute(_req(f))["status"] == "clean"
    f.write_bytes(b"one\r\nTWO\r\n")
    assert engine.compute(_req(f))["status"] == "modified"


@pytest.mark.parametrize(
    ("autocrlf", "expected"),
    [
        ("true", "clean"),
        ("input", "clean"),
        ("yes", "clean"),
        ("on", "clean"),
        ("false", "modified"),
    ],
)
def test_core_autocrlf_is_read_when_no_attribute_decides(
    repo: Path, autocrlf: str, expected: str
) -> None:
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    _git(repo, "config", "core.autocrlf", autocrlf)
    f.write_bytes(b"one\r\ntwo\r\n")
    assert engine.compute(_req(f))["status"] == expected


def test_core_autocrlf_in_the_users_own_config_is_read(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `git config --global core.autocrlf true` is the usual way to set it, and the engine's
    # git calls hide global config: the one read of this key still sees it.
    f = _commit(repo, "a.txt", b"one\ntwo\n")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    f.write_bytes(b"one\r\ntwo\r\n")
    assert engine.compute(_req(f))["status"] == "clean"


def test_a_clean_answer_a_view_refused_is_kept_for_the_next_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # It is published with no cache entry (nothing to page), so the entry check that keeps
    # a modified result must not drop it before a poll has carried it.
    class _Pool:
        def submit(self, fn, *args):
            return None

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    monkeypatch.setattr(engine, "_jobs", {})
    monkeypatch.setattr(engine, "_slots", {})
    monkeypatch.setattr(engine.cache, "entry", lambda diff_id: None)
    req = engine.DiffRequest(path="/x/a.bin", base="snapshot", identity="1")
    clean = {"status": "clean", "diff_id": "a" * 64}

    async def go():
        job = engine.submit(req)
        job.finished_at = float("inf")
        job.future.set_result(clean)
        assert engine.submit(req) is job  # not dropped for lack of an entry
        return await engine.wait(job, 5)

    assert asyncio.run(go()) == clean


def test_an_attribute_beats_core_autocrlf(repo: Path) -> None:
    # `-text` says git does not convert this file, whatever the configuration says.
    _commit(repo, ".gitattributes", b"b.txt -text\n")
    f = _commit(repo, "b.txt", b"one\ntwo\n")
    _git(repo, "config", "core.autocrlf", "true")
    f.write_bytes(b"one\r\ntwo\r\n")
    assert engine.compute(_req(f))["status"] == "modified"


def test_an_unchanged_pair_the_views_refuse_is_clean_not_too_large(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Equal bytes answer "no changes" however large they are: the hex view's cap is for a diff.
    from kiro_crew.dashboard.file_diff import formats_stream

    monkeypatch.setattr(formats_stream, "HEX_MAX_BYTES", 16)
    data = bytes(range(256)) * 4
    f = _commit(repo, "blob.bin", data)
    summary = engine.compute(_req(f))
    assert summary["status"] == "clean" and "reason" not in summary
    f.write_bytes(data + b"x")  # a change still reports the refusal
    assert engine.compute(_req(f))["status"] == "error"


def test_the_same_bytes_are_clean_under_one_rule_and_modified_under_another(repo: Path) -> None:
    # The same LF blob and the same CRLF bytes: `eol=crlf` says clean, `-text` says modified.
    _commit(repo, ".gitattributes", b"a.txt text eol=crlf\nb.txt -text\n")
    a = _commit(repo, "a.txt", b"one\ntwo\n")
    b = _commit(repo, "b.txt", b"one\ntwo\n")
    a.write_bytes(b"one\r\ntwo\r\n")
    b.write_bytes(b"one\r\ntwo\r\n")

    assert engine.compute(_req(a))["status"] == "clean"
    assert engine.compute(_req(b))["status"] == "modified"


def test_a_diff_larger_than_the_whole_cache_budget_is_refused_not_kept(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = _commit(repo, "big.txt", b"a\n" * 2000)
    f.write_bytes(b"b\n" * 2000)
    monkeypatch.setattr(cache, "budget_bytes", lambda: 1000)

    s = engine.compute(_req(f))

    assert (s["status"], s["reason"]) == ("error", "too_large")
    assert [p for p in cache.root().iterdir() if cache.valid_diff_id(p.name)] == []


def test_the_pair_budget_matches_the_panel() -> None:
    assert pair_budget.within_pair_budget("a\n" * 399, "")
    assert not pair_budget.within_pair_budget("a\n" * 400 + "b", "")
    assert not pair_budget.within_pair_budget("x" * (64 * 1024), "y" * (64 * 1024 + 1))
    # An astral character is two code units, as JavaScript's length counts it.
    assert pair_budget.code_units("\U0001f600") == 2


def test_the_deadline_scales_with_size_and_is_capped() -> None:
    assert engine.deadline_secs(0) == 10.0
    assert engine.deadline_secs(20 * 2**20) == 30.0
    assert engine.deadline_secs(10 * 2**30) == 600.0


def test_a_request_with_a_credential_pass_earns_the_larger_allowance() -> None:
    assert engine.deadline_secs(0, redacted=True) == 10.0
    assert engine.deadline_secs(20 * 2**20, redacted=True) == 110.0
    assert engine.deadline_secs(10 * 2**30, redacted=True) == 600.0


def test_a_pass_over_raw_bytes_earns_its_own_allowance_while_it_fits_the_cap() -> None:
    assert engine.deadline_secs(0, raw_bytes=True) == 10.0
    assert engine.deadline_secs(4 * 2**20, raw_bytes=True) == 310.0
    assert engine.deadline_secs(7 * 2**20, redacted=True, raw_bytes=True) == 535.0
    # Past the cap the raw-bytes allowance is not given: it keeps the one it has without.
    assert engine.deadline_secs(8 * 2**20, raw_bytes=True) == 18.0
    assert engine.deadline_secs(8 * 2**20, redacted=True, raw_bytes=True) == 50.0
    assert engine.deadline_secs(10 * 2**30, raw_bytes=True) == 600.0


def test_the_deadline_of_a_diff_is_sized_for_its_credential_pass(repo: Path, monkeypatch) -> None:
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    asked: list[bool] = []
    raw: list[bool] = []
    real = engine.deadline_secs

    def spy(size: int, redacted: bool = False, **kw: bool) -> float:
        asked.append(redacted)
        raw.append(kw.get("raw_bytes", False))
        return real(size, redacted, **kw)

    monkeypatch.setattr(engine, "deadline_secs", spy)  # flake-ok: spy returns the real budget
    engine.compute(engine.DiffRequest(path=str(f), redactor=lambda text: text))
    assert asked and all(asked)
    asked.clear()
    engine.compute(engine.DiffRequest(path=str(f), redactor=None))
    assert asked and not any(asked)
    assert not any(raw)  # a text view's pass reads text


@pytest.mark.parametrize(
    ("name", "old", "new", "view"),
    [
        ("a.db", b"\x00\x01\x02BIN\n", b"\x00\x01\x02BIN changed\n", "hex"),
        ("a.png", _PNG, _PNG + b"\x00more", "media"),
    ],
    ids=["hex", "media"],
)
def test_a_credential_pass_over_raw_bytes_is_given_their_allowance(
    repo: Path, monkeypatch, name: str, old: bytes, new: bytes, view: str
) -> None:
    # A pass over raw bytes costs far more per MiB than a text view's.
    f = _commit(repo, name, old)
    f.write_bytes(new)
    raw: list[bool] = []
    real = engine.deadline_secs

    def spy(size: int, redacted: bool = False, **kw: bool) -> float:
        raw.append(kw.get("raw_bytes", False))
        return real(size, redacted, **kw)

    monkeypatch.setattr(engine, "deadline_secs", spy)  # flake-ok: spy returns the real budget
    s = engine.compute(_req(f, redactor=redact, view=view))

    assert s["view"] == view and s.get("reason") is None, s
    assert True in raw


def test_identical_requests_share_one_job(monkeypatch) -> None:
    submitted: list[object] = []

    class _Pool:
        def submit(self, fn, *args):
            submitted.append(args)

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    monkeypatch.setattr(engine, "_jobs", {})
    req = engine.DiffRequest(path="/x/a.txt", identity="1")
    job = engine.submit(req)
    assert engine.submit(req) is job
    assert len(submitted) == 1
    other = engine.DiffRequest(path="/x/a.txt", identity="2")
    assert engine.submit(other) is job  # the result is not delivered yet
    job.delivered = True
    assert engine.submit(other) is not job
    assert len(submitted) == 2


def test_a_failure_that_ends_between_polls_reaches_the_next_poll(monkeypatch) -> None:
    submitted: list[object] = []

    class _Pool:
        def submit(self, fn, *args):
            submitted.append(args)

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    monkeypatch.setattr(engine, "_jobs", {})
    req = engine.DiffRequest(path="/x/a.txt", identity="1")
    failure = {"status": "error", "reason": "timeout"}

    async def go():
        job = engine.submit(req)
        assert await engine.wait(job, 0.01) is None  # the first poll answers computing
        # The job fails before the client's next poll; no clock is read, so the
        # finish time sits inside the finished-job window whatever "now" is.
        job.finished_at = float("inf")
        job.future.set_result(failure)
        polled = engine.submit(req)
        assert polled is job
        assert await engine.wait(polled, 5) == failure
        # Once a poll has carried the failure, the viewer's retry computes again.
        retried = engine.submit(req)
        assert retried is not job
        return len(submitted)

    assert asyncio.run(go()) == 2


@pytest.mark.parametrize("base, kept", [("head", False), ("index", False), ("snapshot", True)])
def test_a_delivered_result_is_kept_only_for_a_base_git_cannot_move(
    monkeypatch: pytest.MonkeyPatch, base: str, kept: bool
) -> None:
    # The job key names the working file only. A commit, a stage or a moved ref
    # changes a git base without touching the file, so once a git-base result has
    # been answered, the next request computes again. A recorded snapshot cannot
    # move, so its result stays shared for the reuse window.
    class _Pool:
        def submit(self, fn, *args):
            return None

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    monkeypatch.setattr(engine, "_jobs", {})
    monkeypatch.setattr(engine.cache, "entry", lambda diff_id: Path("/entry"))
    req = engine.DiffRequest(path="/x/a.txt", base=base, identity="1")
    good = {"status": "modified", "diff_id": "a" * 64}

    async def go():
        job = engine.submit(req)
        assert job.git_base is (base != "snapshot")
        job.finished_at = float("inf")  # inside the reuse window whatever "now" is
        job.future.set_result(good)
        assert engine.submit(req) is job  # not yet answered: the next poll gets it
        assert await engine.wait(job, 5) == good
        return engine.submit(req) is job

    assert asyncio.run(go()) is kept


def test_a_poll_that_sees_a_newer_file_is_not_answered_with_the_older_jobs_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A file saved while its diff runs: the next poll joins the running job (one running
    # job per file), but the finished result is of the older file. It is not handed out as
    # final, and the poll after that computes the file as it is now.
    class _Pool:
        def submit(self, fn, *args):
            return None

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    monkeypatch.setattr(engine, "_jobs", {})
    monkeypatch.setattr(engine, "_slots", {})
    monkeypatch.setattr(engine, "_withheld", {})
    monkeypatch.setattr(engine, "_waiting", [])
    monkeypatch.setattr(engine, "_drains", 0)
    monkeypatch.setattr(engine.cache, "entry", lambda diff_id: Path("/entry"))
    old_req = engine.DiffRequest(path="/x/a.txt", base="head", identity="1")
    new_req = engine.DiffRequest(path="/x/a.txt", base="head", identity="2")
    older = {"status": "modified", "diff_id": "a" * 64}

    async def go():
        job = engine.submit(old_req)
        assert engine.submit(new_req) is job  # still running: joined
        job.finished_at = float("inf")
        job.future.set_result(older)
        assert await engine.wait(job, 5, identity=new_req.identity) is None  # not final for it
        assert job.delivered is False
        fresh = engine.submit(new_req)
        assert fresh is not job and fresh.identity == "2"
        # The poll that started the older job is still answered with its result.
        assert await engine.wait(job, 5, identity=old_req.identity) == older
        assert job.delivered is True

    asyncio.run(go())


def test_a_file_that_keeps_changing_still_settles_on_a_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A file written for as long as its diff takes shows a new state on every poll, and
    # a job often finishes in the pause between two polls. Each such poll is refused the
    # finished job and starts a fresh one; after a bounded number the result is handed out.
    class _Pool:
        def submit(self, fn, *args):
            return None

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    monkeypatch.setattr(engine, "_jobs", {})
    monkeypatch.setattr(engine, "_slots", {})
    monkeypatch.setattr(engine, "_withheld", {})
    monkeypatch.setattr(engine, "_waiting", [])
    monkeypatch.setattr(engine, "_drains", 0)
    monkeypatch.setattr(engine.cache, "entry", lambda diff_id: Path("/entry"))
    result = {"status": "modified", "diff_id": "a" * 64}

    async def go():
        job = engine.submit(engine.DiffRequest(path="/x/a.txt", base="head", identity="0"))
        for poll in range(1, 20):
            # The job finishes in the pause before the next poll, which sees a newer file.
            if not job.future.done():
                job.finished_at = float("inf")
                job.future.set_result(result)
            req = engine.DiffRequest(path="/x/a.txt", base="head", identity=str(poll))
            job = engine.submit(req)
            if job.future.done():
                out = await engine.wait(job, 5, identity=req.identity)
                if out is not None:
                    return poll, out
        return None, None

    poll, out = asyncio.run(go())
    assert out == result and poll is not None and poll <= engine._MAX_WITHHELD + 2


class _HeldPool:
    """A pool whose workers are all busy: each ``_drain`` handed to it waits."""

    def __init__(self) -> None:
        self.drains: list = []

    def submit(self, fn, *args):
        assert args == ()  # a drain carries no request: the waiting list does
        self.drains.append(fn)


def _held(monkeypatch: pytest.MonkeyPatch, clock: list[float]) -> _HeldPool:
    pool = _HeldPool()
    monkeypatch.setattr(engine, "_pool", lambda: pool)
    monkeypatch.setattr(engine, "_waiting", [])
    monkeypatch.setattr(engine, "_drains", 0)
    monkeypatch.setattr(engine, "_monotonic", lambda: clock[0])
    return pool


def _reqs(n: int) -> list[engine.DiffRequest]:
    return [engine.DiffRequest(path=f"/x/{i}.txt", base="head", identity="1") for i in range(n)]


def test_a_new_view_past_the_limit_takes_the_place_of_the_one_asked_for_longest_ago(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    pool = _held(monkeypatch, clock)
    reqs = _reqs(engine._MAX_WAITING + 1)
    jobs = []
    for r in reqs[:-1]:
        jobs.append(engine.submit(r))
        clock[0] += 1
    assert engine.submit(reqs[1]) is jobs[1]  # a poll of an accepted job

    visible = engine.submit(reqs[-1])

    # The open view is in at once: no wait for a place, and the queue has not grown.
    waiting = [job for _key, job, _req in engine._waiting]
    assert waiting == [*jobs[1:], visible]
    # One drain per waiting job at most, and the drains hold no request.
    assert len(pool.drains) == engine._MAX_WAITING
    # The displaced job is forgotten unrun: a request still on it sees
    # ``computing``, and the next one for its file starts afresh.
    assert not jobs[0].future.done()
    again = engine.submit(reqs[0])
    assert again is not jobs[0] and len(engine._waiting) == engine._MAX_WAITING


def test_a_view_the_reader_closed_gives_up_its_place_before_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    _held(monkeypatch, clock)
    reqs = _reqs(3)
    closed = [engine.submit(r) for r in reqs[:-1]]
    clock[0] += engine._ABANDONED_SECS + 1  # nobody asked for those since

    visible = engine.submit(reqs[-1])

    assert [job for _key, job, _req in engine._waiting] == [visible]
    assert not any(j.future.done() for j in closed)
    # A viewer that comes back computes afresh.
    again = engine.submit(reqs[0])
    assert again is not closed[0] and not again.future.done()


def test_a_running_view_the_reader_left_gives_up_its_worker_to_one_waiting(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Hex view in a hidden tab stops asking while its credential pass holds a
    # worker. Once another view waits for one, the pass stops at its next step.
    clock = [100.0]
    _held(monkeypatch, clock)

    def run(name: str, reader: str) -> tuple[engine.DiffRequest, engine.Job, int]:
        # Bytes of its own per file: two files with the same bytes share one cache entry.
        f = _commit(repo, name, b"\x00\x01\x02BIN " + name.encode() + b"\n")
        f.write_bytes(b"\x00\x01\x02BIN " + name.encode() + b" changed\n")
        calls: list[str] = []
        other = engine.DiffRequest(path=f"/x/{name}.other", identity="1")

        def redactor(text: str) -> str:
            calls.append(text)
            if len(calls) == 1:  # mid-pass the reader opens another file, and 16 s pass
                engine.submit(other)
                clock[0] += engine._ABANDONED_SECS + 1
                if reader != "gone":  # "gone": the reader left the dashboard too
                    engine.submit(other)
                if reader == "back":  # this view is still open: its poll asks again
                    engine.submit(req)
            return text

        req = _req(f, view="hex", redactor=redactor)
        job = engine.submit(req)
        taken = engine._waiting.pop()  # a free worker takes it
        assert taken[1] is job
        engine._run(job, req)
        return req, job, len(calls)

    req, job, called = run("a.db", "moved")
    assert job.future.done()
    stopped = job.future.result()
    assert stopped.get("reason") == "timeout", stopped
    assert called == 1  # it stopped at the next step: the new side never went through the pass
    # It left the table: a viewer that comes back computes afresh.
    again = engine.submit(req)
    assert again is not job and not again.future.done()

    # Still asked for, or nobody asks for the view that waits either: the pass goes on.
    for name, reader in (("b.db", "back"), ("c.db", "gone")):
        req, job, called = run(name, reader)
        assert job.future.done()
        kept = job.future.result()
        assert kept["status"] == "modified" and kept.get("reason") is None, (reader, kept)
        assert called > 1 and engine.submit(req) is job


def test_a_free_worker_takes_the_view_asked_for_most_recently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    pool = _held(monkeypatch, clock)
    ran = []
    monkeypatch.setattr(engine, "_run", lambda job, req: ran.append(req.path))
    reqs = _reqs(3)
    for r in reqs:
        engine.submit(r)
        clock[0] += 1
    engine.submit(reqs[0])  # the reader is back on the first file

    pool.drains[0]()

    assert ran == ["/x/0.txt"]


def test_polls_of_a_file_that_keeps_changing_join_one_job_until_it_is_delivered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each summary poll of a file being appended to carries a new stat, so a new
    # job key. Until a request has carried that file's job's result, every poll
    # joins that job, so the pool holds no backlog and the viewer gets a result.
    gate = threading.Event()
    ran: list[str] = []

    def fake_run(job, req):
        ran.append(req.identity)
        assert gate.wait(FALLBACK_TIMEOUT_SECS), "the test never released the first job"
        job.finished_at = float("inf")
        job.future.set_result({"status": "modified", "diff_id": req.identity})

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(engine, "_pool", lambda: pool)
    monkeypatch.setattr(engine, "_run", fake_run)
    try:
        first = engine.submit(engine.DiffRequest(path="/x/a.log", identity="1"))
        polls = [
            engine.submit(engine.DiffRequest(path="/x/a.log", identity=str(i))) for i in range(2, 6)
        ]
        other = engine.submit(engine.DiffRequest(path="/x/b.log", identity="1"))
        assert all(job is first for job in polls)
        assert other is not first  # another file keeps its own job
        gate.set()
        limit = FALLBACK_TIMEOUT_SECS
        assert asyncio.run(engine.wait(polls[-1], limit))["diff_id"] == "1"
        # Once a poll has carried the result, the next request computes the file's
        # state now.
        after = engine.submit(engine.DiffRequest(path="/x/a.log", identity="6"))
        assert after is not first
        assert after.future.result(limit)["diff_id"] == "6"
        assert other.future.result(limit)["diff_id"] == "1"
    finally:
        gate.set()
        pool.shutdown(wait=True)
    assert sorted(ran) == ["1", "1", "6"]


def test_two_chats_snapshot_diffs_of_one_file_never_share_a_job(monkeypatch) -> None:
    # A snapshot's identity is one chat's recorded change. Another chat's change
    # to the same file is a different diff, even while the first is computing.
    class _Pool:
        def submit(self, fn, *args):
            return None

    monkeypatch.setattr(engine, "_pool", lambda: _Pool())
    a = engine.submit(engine.DiffRequest(path="/x/a.txt", base="snapshot", identity="chat-a"))
    b = engine.submit(engine.DiffRequest(path="/x/a.txt", base="snapshot", identity="chat-b"))
    assert a is not b


def test_a_wait_that_gives_up_leaves_the_job_running() -> None:
    job = engine.Job()

    async def go():
        assert await engine.wait(job, 0.01) is None
        job.future.set_result({"status": "clean"})
        return await engine.wait(job, 5)

    assert asyncio.run(go()) == {"status": "clean"}
    assert isinstance(job.future, concurrent.futures.Future)


def test_a_pass_that_replaced_nothing_counts_none():
    calls = []

    def plain(text: str) -> str:
        calls.append(text)
        return text

    counting = engine._CountingRedactor(plain)
    assert counting("x = 1") == "x = 1" and counting.replaced == 0
    masking = engine._CountingRedactor(lambda t: t.replace("tok", "[REDACTED: credential]"))
    masking("a tok b tok")
    # A placeholder already in the text (a capture-time pass) is not counted again.
    masking("[REDACTED: credential] plain")
    assert masking.replaced == 2


def test_a_new_engine_version_gives_a_new_content_key(monkeypatch) -> None:
    """A summary the older normalizers wrote is never reused after an upgrade."""
    side = sides.Side(exists=True, raw=None, size=1, sha256="a" * 64, mode="100644")

    def key() -> str:
        return engine.content_key(
            side, side, base="head", kind="notebook", view="cells", mode="none"
        )

    current = key()
    monkeypatch.setattr(engine, "ENGINE_VERSION", "3")
    older = key()
    assert len(older) == len(current) == 64 and older != current
