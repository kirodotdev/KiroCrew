"""Two ups on one host, a base still on its way, and an up of the commit a pod already runs.

What is pinned, each from a real-machine run: two host jobs that fetch at once each read the
commit they fetched (their own ref, never ``FETCH_HEAD``) and change the shared clone one at a
time (a lock that waits with a bound); a base another job on the host is still bringing is
waited for and, if still on its way, called ``pending``, never ``gone``; a commit the host
keeps needs no bundle; a kept commit the gateway asked about is named back; and an up of the
commit a pod is already up on leaves it running, while another commit says it rebuilds.

Real ``git`` runs under ``tmp_path``; the user manager, the pod CLI and the job launch are
replaced where a test does not need them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from host_pod_git_helpers import git as _git

from kiro_crew.cloud import host_pod_bundle as hb
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

PUBLIC_URL = "https://github.com/kirodotdev/KiroCrew.git"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the host job runs on POSIX")


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A public repository, two checkouts with a commit each, and a host clone of it."""
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox, "sandboxed_spawn_argv", lambda argv, mode, env=None: (argv, dict(env or {}), None)
    )
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text("public\n", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-q", "-m", "public")
    public = tmp_path / "public.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    heads: dict[str, str] = {}
    bundles: dict[str, str] = {}
    for name in ("a", "b"):
        work = tmp_path / f"work-{name}"
        _git(tmp_path, "clone", "-q", str(public), str(work))
        _git(work, "remote", "set-url", "origin", PUBLIC_URL)
        (work / f"{name}.txt").write_text(name + "\n", encoding="utf-8")
        _git(work, "add", f"{name}.txt")
        _git(work, "commit", "-q", "-m", name)
        heads[name] = _git(work, "rev-parse", "HEAD")
        path = tmp_path / f"{name}.bundle"
        path.write_bytes(hb.build(str(work), heads[name]).data)
        bundles[name] = str(path)
    root = tmp_path / "hostroot"
    root.mkdir()
    # The host's clone of the checkouts' upstream, whose fetches reach the local stand-in.
    repo = Path(job_mod.job_env.clone_dir(str(root), PUBLIC_URL))
    _git(tmp_path, "clone", "-q", "--no-checkout", str(public), str(repo))
    _git(repo, "remote", "set-url", "origin", PUBLIC_URL)
    _git(repo, "config", f"url.{public}.insteadOf", PUBLIC_URL)
    monkeypatch.setattr(job_mod, "ROOT", str(root))
    return {"heads": heads, "bundles": bundles, "public": str(public), "repo": repo}


# ── 1. two jobs fetching at once ──


def _time_with_sleep(sleep):
    """The host job's own ``time`` binding with *sleep* replaced; the stdlib module stays."""
    import time as stdlib_time

    names = {n: getattr(stdlib_time, n) for n in dir(stdlib_time) if not n.startswith("__")}
    names["sleep"] = sleep
    return SimpleNamespace(**names)


def test_two_jobs_fetching_at_once_each_read_the_commit_they_fetched(world, monkeypatch) -> None:
    """Job B fetches in between job A's bundle fetch and A's read of what it got."""
    real = job_mod.must
    interleaved: list[str] = []

    def _must(argv: list, code: str, **kwargs: Any) -> str:
        out = real(argv, code, **kwargs)
        if world["bundles"]["a"] in argv and not interleaved:
            interleaved.append("b")
            job_mod.fetch(
                PUBLIC_URL,
                world["heads"]["b"],
                world["bundles"]["b"],
                deadline(),
                "main",
                "pod-b",
            )
        return out

    def deadline() -> float:
        return time.monotonic() + FALLBACK_TIMEOUT_SECS

    monkeypatch.setattr(job_mod, "must", _must)
    job_mod.fetch(
        PUBLIC_URL, world["heads"]["a"], world["bundles"]["a"], deadline(), "main", "pod-a"
    )
    assert interleaved == ["b"]
    repo = world["repo"]
    assert _git(repo, "rev-parse", job_mod.IN_REF + "pod-a") == world["heads"]["a"]
    assert _git(repo, "rev-parse", job_mod.IN_REF + "pod-b") == world["heads"]["b"]
    git = shutil.which("git") or "git"
    assert job_mod.mode_present(git, str(repo), world["heads"]["a"])
    assert job_mod.mode_present(git, str(repo), world["heads"]["b"])


def test_the_job_never_reads_fetch_head() -> None:
    source = Path(job_mod.__file__).read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert '"FETCH_HEAD"' not in code and "'FETCH_HEAD'" not in code


def test_the_clone_lock_is_exclusive_and_its_wait_is_bounded(world) -> None:
    with job_mod.repo_lock(time.monotonic() + FALLBACK_TIMEOUT_SECS):
        with pytest.raises(job_mod.JobError) as caught:
            with job_mod.repo_lock(time.monotonic() + 1.5):  # flake-ok: the bound under test
                pass
    assert caught.value.code == "phase_timed_out"
    with job_mod.repo_lock(time.monotonic() + FALLBACK_TIMEOUT_SECS):
        pass


def test_a_second_job_takes_the_lock_once_the_first_lets_go(world) -> None:
    got = threading.Event()

    def _second() -> None:
        with job_mod.repo_lock(time.monotonic() + FALLBACK_TIMEOUT_SECS):
            got.set()

    with job_mod.repo_lock(time.monotonic() + FALLBACK_TIMEOUT_SECS):
        thread = threading.Thread(target=_second, daemon=True)
        thread.start()
        assert not got.is_set()
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert got.is_set()


# ── 2. a base on its way is not a base that is gone ──


def _other_fetching(commit: str, monkeypatch: pytest.MonkeyPatch, *, alive: bool) -> None:
    job_mod.write_state("other", phase="fetching", commit=commit)
    monkeypatch.setattr(job_mod, "unit_active", lambda name: alive and name == "other")


def test_a_base_another_job_is_fetching_is_waited_for_then_found(world, monkeypatch) -> None:
    head = world["heads"]["a"]
    _git(world["repo"], "fetch", "-q", world["bundles"]["a"], "HEAD")
    _other_fetching(head, monkeypatch, alive=True)
    git = shutil.which("git") or "git"
    monkeypatch.setattr(
        job_mod, "time", _time_with_sleep(lambda _s: job_mod.keep(git, str(world["repo"]), head))
    )
    assert job_mod.claimed_missing(head, PUBLIC_URL, "mine", wait=FALLBACK_TIMEOUT_SECS) == (
        [],
        [],
    )


def test_a_base_still_on_its_way_after_the_wait_is_pending_not_gone(world, monkeypatch) -> None:
    head = world["heads"]["a"]
    _other_fetching(head, monkeypatch, alive=True)
    assert job_mod.claimed_missing(head, PUBLIC_URL, "mine", wait=0) == ([], [head])
    _other_fetching(head, monkeypatch, alive=False)
    assert job_mod.claimed_missing(head, PUBLIC_URL, "mine", wait=0) == ([head], [])


def _starts(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """``start`` with no user manager, recording what it launches."""
    launched: list[list[str]] = []
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    monkeypatch.setattr(job_mod, "unit_active", lambda name: False)
    monkeypatch.setattr(job_mod, "reset_job", lambda *a: None)
    monkeypatch.setattr(job_mod, "kirocrew", lambda: "/bin/kirocrew")
    # The host has a pod driver, whatever this runner has installed.
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "/bin/kirocrew")

    def _launch(unit: str, name: str, max_secs: int, body: list) -> None:
        launched.append(body)
        job_mod.write_state(name, phase="receiving" if body[3] == "bundle" else "fetching")

    monkeypatch.setattr(job_mod, "launch", _launch)
    return launched


def _start_args(commit: str, claims: str = "-", ask: str = "-") -> list[str]:
    return [
        "pod-a",
        commit,
        "bundle",
        "47123",
        "10",
        "b" * 64,
        PUBLIC_URL,
        claims,
        "main",
        ask,
    ]


def test_start_says_pending_for_a_base_still_on_its_way(world, monkeypatch) -> None:
    launched = _starts(monkeypatch)
    head = world["heads"]["a"]
    monkeypatch.setattr(job_mod, "PENDING_WAIT_SECS", 0)
    job_mod.write_state("other", phase="receiving", commit=head)
    monkeypatch.setattr(job_mod, "unit_active", lambda name: name == "other")
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start(_start_args(world["heads"]["b"], claims=head))
    assert caught.value.code == "bases_pending" and caught.value.detail == head
    assert launched == []


def test_a_commit_the_host_keeps_starts_with_no_bundle(world, monkeypatch) -> None:
    launched = _starts(monkeypatch)
    head = world["heads"]["a"]
    _git(world["repo"], "fetch", "-q", world["bundles"]["a"], "HEAD")
    job_mod.keep(shutil.which("git") or "git", str(world["repo"]), head)
    answer = job_mod.start(_start_args(head, claims="e" * 40))
    assert answer["mode"] == "present" and answer["outcome"] == "starting"
    ((_run, _name, commit, mode, port, size, digest, *_rest),) = launched
    assert (commit, mode, port, size, digest) == (head, "github", "0", "0", "-")


def test_a_kept_commit_the_gateway_asked_about_is_named_back(world, monkeypatch) -> None:
    launched = _starts(monkeypatch)
    head = world["heads"]["a"]
    _git(world["repo"], "fetch", "-q", world["bundles"]["a"], "HEAD")
    job_mod.keep(shutil.which("git") or "git", str(world["repo"]), head)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.start(_start_args(world["heads"]["b"], ask=f"{'e' * 40},{head}"))
    assert caught.value.code == "bases_better" and caught.value.detail == head
    assert launched == []


# ── 3. an up of the commit a pod already runs ──


def _pinned_here(name: str) -> dict:
    """The pin fields ``pod status --json`` prints for the job's own pod *name*."""
    tree = os.path.join(job_mod.ROOT, "wt", name)
    os.makedirs(tree, exist_ok=True)
    return {"pin": "pinned", "checkout": tree}


def _pod_up(
    monkeypatch: pytest.MonkeyPatch, world: dict[str, Any], key: str, status: str = "up"
) -> None:
    """Pod ``pod-a`` up (or *status*) on ``world["heads"][key]``, checked out in its worktree."""
    commit = world["heads"][key]
    job_mod.write_state("pod-a", phase="up", commit=commit, pod={"status": "up"})
    # The clone's origin as that pod's own up left it: its checkout's upstream.
    monkeypatch.setattr(job_mod, "kirocrew", lambda: "/bin/kirocrew")
    tree = os.path.join(job_mod.ROOT, "wt", "pod-a")
    _git(world["repo"], "fetch", "-q", world["bundles"][key], "HEAD")
    _git(world["repo"], "worktree", "add", "-q", "--detach", tree, commit)
    pod = {"status": status, "port": 6123, "health": 200, "pin": "pinned", "checkout": tree}
    monkeypatch.setattr(job_mod, "pod_json", lambda argv, code, timeout=120: dict(pod))


def test_an_up_of_the_commit_a_pod_runs_leaves_it_running(world, monkeypatch) -> None:
    launched = _starts(monkeypatch)
    head = world["heads"]["a"]
    _pod_up(monkeypatch, world, "a")
    answer = job_mod.start(_start_args(head))
    assert answer["outcome"] == "already_running" and answer["commit"] == head
    assert answer["phase"] == "up" and answer["pod"]["health"] == 200
    assert launched == [] and job_mod.read_state("pod-a")["phase"] == "up"


def test_an_up_of_another_commit_says_it_rebuilds_before_it_starts(world, monkeypatch) -> None:
    launched = _starts(monkeypatch)
    old, new = world["heads"]["a"], world["heads"]["b"]
    _pod_up(monkeypatch, world, "a")
    answer = job_mod.start(_start_args(new))
    assert answer["outcome"] == "rebuilding" and answer["previous_commit"] == old
    assert len(launched) == 1 and launched[0][2] == new


def test_a_pod_recorded_up_but_not_running_is_started_again(world, monkeypatch) -> None:
    launched = _starts(monkeypatch)
    head = world["heads"]["a"]
    _pod_up(monkeypatch, world, "a", status="down")
    assert job_mod.start(_start_args(head))["outcome"] == "rebuilding"
    assert len(launched) == 1


def test_scripts_that_start_together_each_write_the_job_through_their_own_temp(tmp_path) -> None:
    """Many scripts on one fresh host at once all find the job and run it."""
    from kiro_crew.cloud import host_pod_scripts as hps

    home = tmp_path / "home"
    home.mkdir()
    text = hps.script("status", "pod-a")
    procs = [
        subprocess.Popen(
            ["/bin/sh", "-c", text],
            env={"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        for _ in range(8)
    ]
    outs = [p.communicate(timeout=FALLBACK_TIMEOUT_SECS) for p in procs]
    assert [p.returncode for p in procs] == [0] * 8, outs
    assert all(hps.RESULT_MARK in out for out, _err in outs)
    leftovers = [p.name for p in (home / "kirocrew-host-pods").iterdir() if ".py." in p.name]
    assert leftovers == []


def test_a_taken_receiver_port_is_refused_port_busy_before_a_job_starts(
    tmp_path, monkeypatch
) -> None:
    import socket

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "kirocrew-host-pods"))
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = str(taken.getsockname()[1])
        args = ["pod-a", "a" * 40, "bundle", port, "10", "b" * 64, PUBLIC_URL, "-", "main", "-"]
        with pytest.raises(job_mod.JobError) as caught:
            job_mod.start(args)
    assert caught.value.code == "port_busy"
    assert not (tmp_path / "kirocrew-host-pods" / "pods" / "pod-a" / "state.json").exists()


@pytest.mark.parametrize(
    ("then", "now", "code"),
    [("boot-1", "boot-2", "host_restarted"), ("boot-1", "boot-1", "pod_stopped")],
)
def test_a_pod_down_since_up_reads_failed_and_says_whether_the_host_restarted(
    tmp_path, monkeypatch, then, now, code
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "kirocrew-host-pods"))
    monkeypatch.setattr(job_mod, "pod_bin", lambda _name: "/bin/true")
    ours = _pinned_here("pod-a")
    monkeypatch.setattr(
        job_mod, "pod_json", lambda *a, **k: {"status": "down", "port": 0, "health": 0, **ours}
    )
    monkeypatch.setattr(job_mod, "boot_id", lambda: now)
    job_mod.write_state("pod-a", phase="up", commit="a" * 40, boot_id=then)
    seen = job_mod.status("pod-a")
    assert seen["phase"] == "failed" and seen["error"].startswith(code + ":")
    assert seen["pod"]["status"] == "down"
    assert job_mod.status("pod-a")["phase"] == "failed"


def test_a_pod_down_for_a_moment_reads_up_again_once_healthy(tmp_path, monkeypatch) -> None:
    """``pod status`` reads ``down`` during a unit's restart backoff or a ``restart``."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "kirocrew-host-pods"))
    monkeypatch.setattr(job_mod, "pod_bin", lambda _name: "/bin/true")
    ours = _pinned_here("pod-a")
    seen = {"status": "down", "port": 0, "health": 0, **ours}
    monkeypatch.setattr(job_mod, "pod_json", lambda *a, **k: dict(seen))
    monkeypatch.setattr(job_mod, "boot_id", lambda: "boot-1")
    job_mod.write_state("pod-a", phase="up", commit="a" * 40, boot_id="boot-1")
    assert job_mod.status("pod-a")["phase"] == "failed"
    seen.update(status="up", health=200)
    assert job_mod.status("pod-a")["phase"] == "up"
    assert job_mod.read_state("pod-a")["phase"] == "up"


def test_a_running_pod_still_reads_up(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "kirocrew-host-pods"))
    monkeypatch.setattr(job_mod, "pod_bin", lambda _name: "/bin/true")
    ours = _pinned_here("pod-a")
    monkeypatch.setattr(
        job_mod, "pod_json", lambda *a, **k: {"status": "up", "health": 200, **ours}
    )
    job_mod.write_state("pod-a", phase="up", commit="a" * 40, boot_id="b")
    assert job_mod.status("pod-a")["phase"] == "up"
    assert job_mod.boot_id() == "" or len(job_mod.boot_id()) >= 8
