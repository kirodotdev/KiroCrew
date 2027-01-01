"""What the host job asks of the host and of the upstream before it acts.

``upstream_lacks`` runs with real git against an upstream folder under ``tmp_path``. Pinned
here:

* the upstream's branch comes back only when the upstream does not serve the commit asked,
  and nothing is claimed when there is no clone, no upstream or no free lock;
* the clone's one origin is the upstream asked, and no probe ref stays in it;
* a ``starting`` job with no process is judged only once its pod's name is free, and a
  host that cannot say its free space reads as none.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

import pytest
from host_pod_git_helpers import git as _git

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_probe as job_probe

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

POD = "fix-login"


@pytest.fixture()
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    Path(job_mod.ROOT).mkdir()
    return Path(job_mod.ROOT)


def _upstream(tmp_path: Path) -> tuple:
    """``(folder, tip)`` of an upstream with one commit on ``main``."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q", "-b", "main")
    (upstream / "a.txt").write_text("a\n", encoding="utf-8")
    _git(upstream, "add", "a.txt")
    _git(upstream, "commit", "-q", "-m", "a")
    return upstream, _git(upstream, "rev-parse", "HEAD")


def _clone(upstream: Path, repo_url: str) -> Path:
    clone = Path(job_mod.job_env.clone_dir(job_mod.ROOT, repo_url))
    clone.parent.mkdir(parents=True, exist_ok=True)
    _git(clone.parent, "clone", "-q", str(upstream), str(clone))
    return clone


def _probe_refs(clone: Path) -> str:
    return _git(clone, "for-each-ref", job_probe.PROBE_REF)


#: A well-formed commit no repository here holds.
GONE = "f" * 40


def test_a_commit_the_upstream_no_longer_serves_answers_the_branchs_commit(tmp_path, root) -> None:
    upstream, tip = _upstream(tmp_path)
    url = str(upstream)
    clone = _clone(upstream, url)
    # A clone pointed elsewhere since is set back to the upstream asked.
    _git(clone, "config", "remote.origin.url", str(tmp_path / "elsewhere"))
    assert job_probe.upstream_lacks(job_mod, url, "main", GONE, POD) == tip
    assert _git(clone, "config", "--get-all", "remote.origin.url") == url
    assert _probe_refs(clone) == ""


def test_a_commit_the_upstream_serves_is_not_lacked(tmp_path, root) -> None:
    upstream, tip = _upstream(tmp_path)
    url = str(upstream)
    clone = _clone(upstream, url)
    assert job_probe.upstream_lacks(job_mod, url, "main", tip, POD) == ""
    assert _probe_refs(clone) == ""


def test_an_upstream_named_by_its_hash_is_the_clones_own_origin(tmp_path, root) -> None:
    upstream, tip = _upstream(tmp_path)
    ref = "sha256:" + hashlib.sha256(str(upstream).encode("utf-8")).hexdigest()
    clone = _clone(upstream, ref)
    assert job_probe.upstream_lacks(job_mod, ref, "main", GONE, POD) == tip
    assert _git(clone, "config", "--get-all", "remote.origin.url") == str(upstream)


@pytest.mark.parametrize("missing", ["clone", "branch", "upstream"])
def test_nothing_is_claimed_of_an_upstream_that_cannot_answer(tmp_path, root, missing) -> None:
    upstream, _tip = _upstream(tmp_path)
    url = str(upstream)
    if missing != "clone":
        _clone(upstream, url)
    if missing == "upstream":
        shutil.rmtree(upstream)
    branch = "gone" if missing == "branch" else "main"
    assert job_probe.upstream_lacks(job_mod, url, branch, GONE, POD) == ""


def test_an_upstream_is_not_asked_while_a_job_holds_the_clone(tmp_path, root, monkeypatch) -> None:
    upstream, _tip = _upstream(tmp_path)
    url = str(upstream)
    _clone(upstream, url)
    monkeypatch.setattr(job_probe, "UPSTREAM_ASK_SECS", 0)
    asked: list = []

    def _held() -> None:
        raise AssertionError("the free lock is taken at once")

    with job_mod.file_lock(job_mod.REPO_LOCK, _held):
        monkeypatch.setattr(job_mod, "run", lambda argv, **_k: asked.append(argv))
        assert job_probe.upstream_lacks(job_mod, url, "main", GONE, POD) == ""
    assert asked == []


def test_a_starting_job_with_no_process_fails_once_the_pods_name_is_free(root, monkeypatch) -> None:
    job_mod.write_state(POD, phase="starting")
    monkeypatch.setattr(job_mod, "job_info", lambda _name: {"Result": "exit-code"})
    monkeypatch.setattr(job_mod, "job_alive", lambda _info: False)
    monkeypatch.setattr(job_mod, "job_log", lambda *_a: "")
    state, alive = job_probe.judge(job_mod, POD, job_mod.read_state(POD), {}, False)
    assert not alive and state["phase"] == "failed"
    assert state["error"].startswith("job_gone: ") and "exit-code" in state["error"]


def test_a_starting_job_is_left_as_it_is_while_another_verb_holds_the_pods_name(
    root, monkeypatch
) -> None:
    job_mod.write_state(POD, phase="starting")
    monkeypatch.setattr(job_mod, "job_info", lambda _name: {})
    monkeypatch.setattr(job_mod, "job_alive", lambda _info: False)
    with job_mod.file_lock(job_mod.LOCK_LEAF % POD, lambda: None):
        state, alive = job_probe.judge(job_mod, POD, job_mod.read_state(POD), {}, False)
    assert not alive and state["phase"] == "starting"
    assert job_mod.read_state(POD)["phase"] == "starting"


def test_a_job_that_cannot_be_read_is_not_judged(root, monkeypatch) -> None:
    job_mod.write_state(POD, phase="starting")

    def _unread(_name: str) -> dict:
        raise job_mod.JobError("status_failed", "the job cannot be read")

    monkeypatch.setattr(job_mod, "job_info", _unread)
    with pytest.raises(job_mod.JobError) as caught:
        job_probe.judge(job_mod, POD, job_mod.read_state(POD), {}, False)
    assert caught.value.code == "status_failed"
    assert job_mod.read_state(POD)["phase"] == "starting"


def test_a_host_that_cannot_say_its_free_space_reads_as_none(root, monkeypatch) -> None:
    def _unreadable(_path: str) -> object:
        raise OSError("no such filesystem")

    monkeypatch.setattr(job_probe.shutil, "disk_usage", _unreadable)
    monkeypatch.setattr(job_mod.job_env, "refresh", lambda _root: None)
    monkeypatch.setattr(job_mod.job_env, "which", lambda *_a: "")
    monkeypatch.setattr(job_mod.job_env, "best_git", lambda _root: "")
    monkeypatch.setattr(job_mod.job_env, "best_node", lambda _root: "")
    monkeypatch.setattr(job_mod, "installed_kirocrew", lambda: "")
    monkeypatch.setattr(job_mod, "choose_driver", lambda: {"driver": "", "reason": "none"})
    monkeypatch.setattr(job_mod, "bootstrap_python", lambda: "")
    monkeypatch.setattr(job_mod, "SYSTEMD_MARK", str(root / "no-systemd"))
    monkeypatch.setattr(job_mod, "backend", lambda: "detached")
    monkeypatch.setattr(job_mod, "pod_runner", lambda: "")
    answer = job_probe.probe(job_mod, "https://github.com/kirodotdev/KiroCrew.git")
    assert answer["free_bytes"] == 0 and answer["egress"] is False
