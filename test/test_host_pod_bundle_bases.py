"""Which earlier file versions ``cloud/host_pod_bundle.py`` asks for, and how it fetches them.

What is pinned, each against a real ``git`` in ``tmp_path``:

* the versions a thin pack deltas against are the boundary's files at every path a
  commit of the range writes, so a version a later commit deletes is still asked for,
  and a change of mode alone asks for none;
* a probe whose listing fails is incomplete, never an answer that nothing is absent;
* a shallow checkout whose commits reach its shallow cut is refused before any pack;
* the fill command fetches nothing when nothing is missing, and asks each promisor in
  turn; the refusal's command lists only the range the bundle is cut against;
* the fill's config probe runs through the sandbox chokepoint, after the cheap budget
  check;
* a build told the upstream's branch lacks the commit cuts against the commit named.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import test_host_pod_bundle_git as base_tests
from host_pod_git_helpers import git as _git
from host_pod_git_helpers import git_env

from kiro_crew.cloud import host_pod_bundle as hb
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="app host pods need a POSIX gateway"
)

PUBLIC_URL = base_tests.PUBLIC_URL
# The fixtures this module shares with the bundle's git tests, by name.
bare, unsandboxed = base_tests.bare, base_tests.unsandboxed

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the commands run under sh")


def _bash(command: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", command],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _deadline() -> float:
    return hb.time.monotonic() + hb.BUILD_SECS


@pytest.fixture()
def chain(tmp_path: Path, unsandboxed: None) -> dict[str, Any]:
    """A partial clone of a branch that edits ``f.txt``, deletes it, then changes ``g.txt``'s
    mode alone, over upstream ``main``; the clone holds no blob."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "f.txt").write_text("".join(f"line {i}\n" for i in range(3000)), encoding="utf-8")
    (seed / "g.txt").write_text("g\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "A")
    _git(seed, "checkout", "-q", "-b", "pr")
    (seed / "f.txt").write_text("edited\n", encoding="utf-8")
    _git(seed, "commit", "-q", "-am", "P1")
    _git(seed, "rm", "-q", "f.txt")
    _git(seed, "commit", "-q", "-m", "P2")
    _git(seed, "update-index", "--chmod=+x", "g.txt")
    _git(seed, "commit", "-q", "-m", "P3")
    public = tmp_path / "public.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    _git(public, "config", "uploadpack.allowfilter", "true")
    work = tmp_path / "work"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--filter=blob:none",
        "--no-checkout",
        f"file://{public}",
        str(work),
    )
    base = _git(work, "rev-parse", "origin/main", lazy=False)
    head = _git(work, "rev-parse", "origin/pr", lazy=False)
    return {
        "work": work,
        "base": base,
        "head": head,
        "f": _git(work, "rev-parse", f"{base}:f.txt", lazy=False),
    }


def test_a_version_a_later_commit_deletes_is_asked_for_and_a_mode_change_is_not(chain) -> None:
    c = chain
    missing = hb.missing_bases(str(c["work"]), [c["base"]], c["head"], _deadline())
    assert [(m.oid, m.path) for m in missing] == [(c["f"], "f.txt")]


@posix_only
def test_the_fill_command_lists_what_the_probe_lists(chain) -> None:
    c = chain
    listing = hb._fill_listing(str(c["work"]), [c["base"]], c["head"])
    done = _bash("set -o pipefail; " + listing, c["work"])
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [c["f"]]


def test_a_listing_that_fails_is_an_incomplete_probe(chain, monkeypatch) -> None:
    c = chain
    real = hb._git

    def _failing(checkout: str, *args: str, **kwargs: Any) -> Any:
        if "diff-tree" in args:
            return 128, b"", b"fatal: bad tree"
        return real(checkout, *args, **kwargs)

    monkeypatch.setattr(hb, "_git", _failing)
    with pytest.raises(hb.BundleRefused) as caught:
        hb.missing_bases(str(c["work"]), [c["base"]], c["head"], _deadline())
    assert caught.value.code == "probe_incomplete" and "bad tree" in caught.value.detail


def test_a_shallow_checkout_whose_range_reaches_its_cut_is_refused(
    tmp_path: Path, unsandboxed: None
) -> None:
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "a.txt").write_text("a\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "A0")
    _git(seed, "checkout", "-q", "-b", "pr")
    for n in (1, 2):
        (seed / "p.txt").write_text(f"{n}\n", encoding="utf-8")
        _git(seed, "add", ".")
        _git(seed, "commit", "-q", "-m", f"P{n}")
    _git(seed, "checkout", "-q", "main")
    (seed / "a.txt").write_text("a1\n", encoding="utf-8")
    _git(seed, "commit", "-q", "-am", "A1")
    work = tmp_path / "work"
    url = f"file://{seed}"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--depth",
        "1",
        "--no-single-branch",
        "--no-checkout",
        url,
        str(work),
    )
    _git(work, "remote", "set-url", "origin", PUBLIC_URL)
    head = _git(work, "rev-parse", "origin/pr")
    _git(work, "update-ref", "refs/heads/feat", head)
    _git(work, "symbolic-ref", "HEAD", "refs/heads/feat")
    with pytest.raises(hb.BundleRefused) as caught:
        hb.build(str(work), head)
    assert caught.value.code == "shallow_checkout" and head[:16] in caught.value.detail


@posix_only
def test_the_fill_command_fetches_nothing_when_nothing_is_missing(bare, tmp_path) -> None:
    work, public, base, head = bare
    _git(work, "cat-file", "-p", f"{base}:f.txt")  # filled, lazily
    seed = tmp_path / "seed"
    _git(seed, "branch", "other", "main")
    _git(seed, "push", "-q", str(public), "other")
    done = _bash(hb.fill_command(str(work), [base], head, "origin"), work)
    assert done.returncode == 0, done.stderr
    assert _git(work, "for-each-ref", "refs/remotes/origin/other", lazy=False) == ""


@posix_only
def test_the_refusals_command_asks_each_promisor_until_one_has_them(bare, tmp_path) -> None:
    work, public, _base, head = bare
    _git(work, "remote", "add", "aaa", f"file://{tmp_path / 'gone.git'}", lazy=False)
    _git(work, "config", "remote.aaa.promisor", "true", lazy=False)
    _git(work, "remote", "add", "upstream", PUBLIC_URL, lazy=False)
    _git(work, "update-ref", "refs/remotes/upstream/main", "refs/remotes/origin/main", lazy=False)
    with pytest.raises(hb.BundleRefused) as caught:
        hb.build(str(work), head)
    assert caught.value.code == "partial_clone_missing"
    command = caught.value.detail.split("then try again: ", 1)[1]
    assert command.startswith("for r in aaa origin; do ")
    done = _bash(command, work)
    assert done.returncode == 0, done.stderr
    assert hb.build(str(work), head).mode == "bundle"


def test_the_refusals_command_lists_only_the_range_the_bundle_is_cut_against() -> None:
    sent = "c" * 40
    refused = hb._missing_refusal("/w", ("refs/remotes/origin/main",), (sent,), ["x"], ["o"])
    assert f"HEAD --not refs/remotes/origin/main {sent[:16]} |" in refused.detail
    assert sent not in refused.detail


def test_a_fill_over_its_budget_never_runs_the_config_probe(monkeypatch) -> None:
    def _probe(*_a: Any, **_k: Any) -> str:
        raise AssertionError("the config probe ran for a fill its budget refuses")

    monkeypatch.setattr(hb, "repo_exec_config_reason", _probe)
    over = [hb.MissingBase("a" * 40, "f.txt", hb.MAX_FILL_BYTES + 1)]
    assert "is over the" in hb.fill_missing("/nowhere", over, PUBLIC_URL)


def test_the_fills_config_probe_runs_through_the_sandbox(bare, monkeypatch) -> None:
    work, public, base, _head = bare
    import kiro_crew.sandbox as sandbox

    seen: list[list[str]] = []

    def _spawn(argv: Any, mode: str, env: Any = None) -> Any:
        seen.append(list(argv))
        return list(argv), dict(env or {}), None

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", _spawn)
    monkeypatch.setattr(hb.hpu, "allowed", lambda url: url.startswith("file://"))
    blob = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    assert hb.fill_missing(str(work), [hb.MissingBase(blob, "f.txt", 1)], f"file://{public}") == ""
    assert any("--git-common-dir" in argv for argv in seen), seen


def test_a_build_told_the_upstream_lacks_the_commit_cuts_against_the_commit_named(
    tmp_path: Path, unsandboxed: None
) -> None:
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "a.txt").write_text("a\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "P0")
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(seed), str(work))
    _git(work, "remote", "set-url", "origin", PUBLIC_URL)
    tip = _git(work, "rev-parse", "HEAD")
    (work / "x.txt").write_text("x\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "X")
    head = _git(work, "rev-parse", "HEAD")
    # The checkout's copy of the branch says the upstream has X: it was force-pushed since.
    _git(work, "update-ref", "refs/remotes/origin/main", head)
    assert hb.build(str(work), head).mode == "github"
    cut = hb.build(str(work), head, upstream_tip=tip)
    assert cut.mode == "bundle" and cut.data.startswith(f"# v2 git bundle\n-{tip}\n".encode())
    whole = hb.build(str(work), head, upstream_tip="d" * 40)
    assert whole.mode == "bundle" and whole.data.startswith(
        f"# v2 git bundle\n{head} HEAD".encode()
    )
