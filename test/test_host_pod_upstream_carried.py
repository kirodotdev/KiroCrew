"""An upstream other than the public repository crosses the forward, never a script.

What is pinned: its URL, which may grant access by itself (a secret gist), is in no Run
Command parameter; the script names it by its SHA-256; the receiver's stream starts with
it, for a bundle and for a commit the host already keeps; and the host's receiver takes a
URL line only when its SHA-256 is the one the script named.

Uses the fake host of ``test_app_host_pods_sdk``; the receiver runs for real on loopback.
"""

from __future__ import annotations

import hashlib
import socket
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import test_app_host_pods_sdk as base
from host_pod_git_helpers import git as _git
from test_app_host_pods_sdk import POD, _host_job, _parameters_text, _run, _sdk

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="app host pods need a POSIX gateway"
)

# The fixtures of the module these tests share a fake host with, by name.
_home = base._home
checkout, forwards, granted = base.checkout, base.forwards, base.granted
host, rows, state, unsandboxed_git = base.host, base.rows, base.state, base.unsandboxed_git

SECRET_PATH = "u/capability-words-only-the-owner-holds"
FORK_URL = f"https://git.example.com/{SECRET_PATH}.git"


def _fork(checkout: Any) -> tuple:
    work, head = checkout
    _git(work, "remote", "set-url", "origin", FORK_URL)
    return work, head


def test_a_forks_url_crosses_the_forward_with_the_bundle(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = _fork(checkout)
    job = _host_job(state)
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["mode"] == "bundle"
    assert SECRET_PATH not in _parameters_text(host)
    (start,) = [v for v in host.verbs if v[0] == "start"]
    assert start[7] == hps.upstream_ref(FORK_URL) and start[7].startswith("sha256:")
    (sent,) = forwards["send"]
    assert sent[2].startswith(FORK_URL.encode() + b"\n") and len(sent[2]) > len(FORK_URL) + 1


def test_a_forks_url_crosses_the_forward_when_the_host_keeps_the_commit(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = _fork(checkout)
    job = _host_job(state)
    host.answers["start"] = {"ok": True, "outcome": "starting", "mode": "present"}
    _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    (start,) = [v for v in host.verbs if v[0] == "start"]
    assert start[4] != "0", "the receiver's port goes with the upstream"
    assert [s[2] for s in forwards["send"]] == [FORK_URL.encode() + b"\n"]


def test_the_public_repository_is_named_as_it_always_was() -> None:
    assert hps.upstream_ref(hps.REPO_URL) == hps.REPO_URL


def _receiver(tmp_path: Any, monkeypatch: Any, ref: str) -> tuple:
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "RECEIVE_SECS", default_timeout())
    made: list[socket.socket] = []

    def make(*args: Any) -> socket.socket:
        made.append(socket.socket(*args))
        return made[-1]

    names = ("AF_INET", "SOCK_STREAM", "SOL_SOCKET", "SO_REUSEADDR", "timeout")
    spelled = {n: getattr(socket, n) for n in names}
    monkeypatch.setattr(job_mod, "socket", SimpleNamespace(socket=make, **spelled))
    out: dict[str, Any] = {}

    def go() -> None:
        try:
            out["got"] = job_mod.receive_upstream(POD, 0, 0, "-", ref)
        except job_mod.JobError as exc:
            out["error"] = exc.code

    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    wait_until(lambda: job_mod.read_state(POD).get("phase") == "receiving")
    return made[0].getsockname()[1], thread, out


def test_the_receiver_takes_only_the_url_its_script_named(tmp_path, monkeypatch) -> None:
    ref = "sha256:" + hashlib.sha256(FORK_URL.encode()).hexdigest()
    port, thread, out = _receiver(tmp_path, monkeypatch, ref)
    other = "https://git.example.com/someone/else.git"
    with socket.create_connection(("127.0.0.1", port)) as wrong:
        wrong.sendall(other.encode() + b"\n")
        wrong.settimeout(default_timeout())
        assert wrong.recv(3) == b""
    with socket.create_connection(("127.0.0.1", port)) as right:
        right.sendall(FORK_URL.encode() + b"\n")
        right.settimeout(default_timeout())
        assert right.recv(3) == b"ok\n"
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert out["got"] == ("", FORK_URL)
