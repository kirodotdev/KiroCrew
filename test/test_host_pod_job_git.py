"""The host job's own git, with real ``git`` on clones in ``tmp_path``.

What is pinned:

* each upstream has a clone of its own, so an up of one upstream never changes another's
  ``origin``, its kept commits or its worktrees, and a worktree of another clone is moved
  to the one its up fetched into;
* a clone's ``origin`` is the one URL asked for, whatever the user's default remote name;
* a bundle whose bases are here needs no branch upstream, and a commit the clone lacks is
  never asked of the promisor;
* a folder at a clone's or a worktree's place that is not the job's own is never checked
  out over or deleted;
* the git probes of a ``start`` share one deadline, and its wait for a base begins when
  it is called;
* a lock file that cannot be opened is a named refusal, and the gateway gives the name back;
* a command's standard error keeps its newest bytes only, and the job's git speaks
  English and reads no replace refs.

Every upstream URL is rewritten to a bare repository in ``tmp_path`` by the user config
the job's git reads (``GIT_CONFIG_GLOBAL``), so nothing leaves this machine.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from git_maintenance_helpers import git_global_config_text
from host_pod_git_helpers import git as _git

from kiro_crew.apps import host_pods_sdk
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_env as job_env
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

X_URL = "https://example.test/team/x.git"
Y_URL = "https://example.test/fork/y.git"


def _deadline() -> float:
    return time.monotonic() + FALLBACK_TIMEOUT_SECS


def _upstream(tmp_path: Path, name: str) -> tuple[Path, str]:
    """A bare upstream that serves partial clones, and its ``main`` commit."""
    seed = tmp_path / f"seed-{name}"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text(name + "\n", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-q", "-m", name)
    bare = tmp_path / f"{name}.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    _git(bare, "config", "uploadpack.allowfilter", "true")
    return bare, _git(bare, "rev-parse", "main")


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    x, cx = _upstream(tmp_path, "x")
    y, cy = _upstream(tmp_path, "y")
    config = tmp_path / "gitconfig"
    config.write_text(
        git_global_config_text() + f'[url "{x.as_uri()}"]\n\tinsteadOf = {X_URL}\n'
        f'[url "{y.as_uri()}"]\n\tinsteadOf = {Y_URL}\n',
        encoding="utf-8",
    )
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "hostroot"
    root.mkdir()
    monkeypatch.setattr(job_mod, "ROOT", str(root))
    # The job's environment as the script hands it over, without the host's tool search.
    monkeypatch.setattr(job_mod, "env", lambda: dict(os.environ))
    return {"x": x, "cx": cx, "y": y, "cy": cy, "config": config, "root": root}


def _up(url: str, commit: str, name: str, bundle: str = "") -> str:
    """One up's fetch and checkout, as ``run_job`` does them."""
    repo = job_mod.fetch(url, commit, bundle, _deadline(), "main", name)
    return job_mod.checkout(repo, name, commit, _deadline())


def _tree(name: str) -> Path:
    return Path(job_mod.ROOT) / "wt" / name


# ── one clone per upstream ──


def test_an_up_of_another_upstream_changes_no_other_pods_clone(world) -> None:
    _up(X_URL, world["cx"], "a")
    _up(Y_URL, world["cy"], "b")
    assert _git(_tree("a"), "remote", "get-url", "origin") == X_URL
    assert _git(_tree("b"), "remote", "get-url", "origin") == Y_URL
    assert _git(_tree("a"), "rev-parse", "HEAD") == world["cx"]
    # A commit kept for one upstream is not kept for another, which never had it.
    assert job_mod.kept([world["cx"]], X_URL, _deadline()) == [world["cx"]]
    assert job_mod.kept([world["cx"]], Y_URL, _deadline()) == []


def test_a_worktree_of_another_clone_moves_to_the_clone_its_up_fetched_into(world) -> None:
    _up(X_URL, world["cx"], "a")
    tree = _up(Y_URL, world["cy"], "a")
    assert _git(Path(tree), "rev-parse", "HEAD") == world["cy"]
    assert job_env.worktree_clone(job_mod.ROOT, tree) == job_env.clone_dir(job_mod.ROOT, Y_URL)


def test_a_clones_origin_is_the_one_url_asked_for(world) -> None:
    _up(X_URL, world["cx"], "a")
    repo = Path(job_env.clone_dir(job_mod.ROOT, X_URL))
    _git(repo, "config", "--replace-all", "remote.origin.url", "https://example.test/other.git")
    _git(repo, "config", "--add", "remote.origin.url", X_URL)
    job_mod.fetch(X_URL, world["cx"], "", _deadline(), "main", "a")
    assert _git(repo, "config", "--get-all", "remote.origin.url") == X_URL


def test_a_clone_names_its_remote_origin_whatever_the_users_default(world) -> None:
    with world["config"].open("a", encoding="utf-8") as fh:
        fh.write("[clone]\n\tdefaultRemoteName = upstream\n")
    tree = _up(X_URL, world["cx"], "a")
    assert _git(Path(tree), "rev-parse", "HEAD") == world["cx"]


def test_a_bundle_whose_bases_are_here_needs_no_branch_upstream(world, tmp_path) -> None:
    _up(X_URL, world["cx"], "a")
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(world["x"]), str(work))
    (work / "next.txt").write_text("next\n", encoding="utf-8")
    _git(work, "add", "next.txt")
    _git(work, "commit", "-q", "-m", "next")
    head = _git(work, "rev-parse", "HEAD")
    bundle = tmp_path / "next.bundle"
    _git(work, "bundle", "create", "-q", str(bundle), "HEAD", "^" + world["cx"])
    # The upstream renamed its default branch since the checkout last fetched.
    _git(world["x"], "branch", "-m", "main", "trunk")
    tree = _up(X_URL, head, "a", str(bundle))
    assert _git(Path(tree), "rev-parse", "HEAD") == head


def test_a_commit_the_clone_lacks_is_never_asked_of_the_promisor(world, tmp_path) -> None:
    _up(X_URL, world["cx"], "a")
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(world["x"]), str(work))
    (work / "later.txt").write_text("later\n", encoding="utf-8")
    _git(work, "add", "later.txt")
    _git(work, "commit", "-q", "-m", "later")
    later = _git(work, "rev-parse", "HEAD")
    _git(work, "push", "-q", "origin", "HEAD:main")
    assert job_mod.kept([later], X_URL, _deadline()) == []
    repo = Path(job_env.clone_dir(job_mod.ROOT, X_URL))
    assert _git(repo, "rev-list", "--missing=print", "--no-walk", later) == "?" + later


# ── what is not the job's own ──


def test_an_unrelated_checkout_at_the_worktrees_place_is_left_as_it_is(world, tmp_path) -> None:
    repo = job_mod.fetch(X_URL, world["cx"], "", _deadline(), "main", "a")
    tree = _tree("a")
    tree.parent.mkdir(parents=True)
    _git(tmp_path, "clone", "-q", str(world["x"]), str(tree))
    (tree / "README.md").write_text("the owner's own edit\n", encoding="utf-8")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.checkout(repo, "a", world["cx"], _deadline())
    assert caught.value.code == "checkout_failed"
    assert (tree / "README.md").read_text(encoding="utf-8") == "the owner's own edit\n"


def test_a_folder_at_the_clones_place_is_never_deleted(world) -> None:
    place = Path(job_env.clone_dir(job_mod.ROOT, X_URL))
    place.mkdir(parents=True)
    (place / "notes.txt").write_text("mine\n", encoding="utf-8")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.fetch(X_URL, world["cx"], "", _deadline(), "main", "a")
    assert caught.value.code == "fetch_failed"
    assert (place / "notes.txt").read_text(encoding="utf-8") == "mine\n"


def test_a_down_leaves_an_unrelated_folder_at_the_worktrees_place(world, monkeypatch) -> None:
    monkeypatch.setattr(job_mod, "stop_job", lambda *_a, **_k: None)
    monkeypatch.setattr(job_mod, "reset_job", lambda *_a: None)
    job_mod.write_state("a", pod_up_ran=False)  # no pod up ran: no driver is asked
    tree = _tree("a")
    (tree / ".git").mkdir(parents=True)
    (tree / "notes.txt").write_text("mine\n", encoding="utf-8")
    job_mod.down("a")
    assert (tree / "notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert not Path(job_mod.pod_dir("a")).exists()


# ── deadlines ──


def test_the_starts_git_probes_end_by_its_deadline(world, monkeypatch) -> None:
    (Path(job_env.clone_dir(job_mod.ROOT, X_URL)) / ".git").mkdir(parents=True)
    asked: list[float] = []

    def _run(argv: list, *, timeout: float = 600, **_k: Any) -> subprocess.CompletedProcess:
        asked.append(timeout)
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(job_mod, "run", _run)
    commits = ["a" * 40, "b" * 40]
    assert job_mod.kept(commits, X_URL, time.monotonic() + 5) == []
    assert len(asked) == 2 and all(t <= 5 for t in asked)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.kept(commits, X_URL, time.monotonic())
    assert caught.value.code == "timed_out" and len(asked) == 2


def test_the_wait_for_a_base_begins_when_it_is_asked(monkeypatch) -> None:
    """A slow first probe uses up the wait; it does not start it."""
    clock = [0.0]
    probes: list[list] = []

    def _kept(commits: list, _url: str, _until: float) -> list:
        probes.append(commits)
        clock[0] += 100.0
        return []

    def _sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(job_mod, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=_sleep))
    monkeypatch.setattr(job_mod, "kept", _kept)
    monkeypatch.setattr(job_mod, "in_flight", lambda _c, _n: True)
    head = "c" * 40
    assert job_mod.claimed_missing(head, X_URL, "me", 10, 1000.0) == ([], [head])
    assert probes == [[head]]


def test_a_lock_that_cannot_be_opened_is_named_and_gives_the_name_back(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "not-a-folder"
    root.write_text("", encoding="utf-8")
    monkeypatch.setattr(job_mod, "ROOT", str(root))
    args = ["a", "a" * 40, "github", "0", "0", "-", X_URL, "-", "main", "-"]
    assert job_mod.main(["start", *args]) == 1
    line = capsys.readouterr().out.strip()
    assert json.loads(line[len(job_mod.MARK) :])["code"] == "lock_failed"
    assert "lock_failed" in host_pods_sdk._NOTHING_STARTED


# ── how a command runs ──


def test_a_command_keeps_only_the_newest_of_its_standard_error(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(job_mod, "env", lambda: dict(os.environ))
    script = "head -c 3000000 /dev/zero | tr '\\000' a >&2; printf done >&2; printf out"
    done = job_mod.run(["sh", "-c", script], timeout=FALLBACK_TIMEOUT_SECS, cwd=str(tmp_path))
    assert done.returncode == 0 and done.stdout == "out"
    assert len(done.stderr) == job_env.ERR_KEEP and done.stderr.endswith("aadone")


def test_the_jobs_git_speaks_english(tmp_path, monkeypatch) -> None:
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nprintf "%s|%s" "$LC_ALL" "${LANGUAGE-unset}"\n', encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")
    monkeypatch.setattr(job_mod, "env", lambda: dict(os.environ))
    done = job_mod.run([str(fake)], timeout=FALLBACK_TIMEOUT_SECS, cwd=str(tmp_path))
    assert done.stdout == "C|unset"


def test_the_jobs_git_reads_no_replace_refs(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    trees = []
    for text in ("first", "second"):
        (repo / "f.txt").write_text(text + "\n", encoding="utf-8")
        _git(repo, "add", "f.txt")
        _git(repo, "commit", "-q", "-m", text)
        trees.append((_git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "HEAD^{tree}")))
    (first, first_tree), (second, _second_tree) = trees
    _git(repo, "replace", first, second)
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setattr(job_mod, "env", lambda: dict(os.environ))
    git = job_mod.git_bin()
    done = job_mod.run(
        [git, "-C", str(repo), "rev-parse", first + "^{tree}"], timeout=FALLBACK_TIMEOUT_SECS
    )
    assert done.stdout.strip() == first_tree
