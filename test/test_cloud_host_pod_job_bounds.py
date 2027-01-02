"""The host job's own bounds on the reads the gateway waits for, and a refused mint.

What is pinned: a ``logs`` read ends within ``ANSWER_WORK_SECS`` however long each of its
commands takes; ``url`` and the token's mint each run under the host's own bound, which
the gateway's wait exceeds (``test_app_host_pods_sdk_answers``); a mint the host refuses
is told to the proven connection by its code, so the gateway stops at once; and an API
read's query goes to the pod CLI on its standard input, never in its arguments.

Uses the recorder of ``test_cloud_host_pod_job``; the handout runs for real on loopback.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from test_cloud_host_pod_job import (  # noqa: F401 - the fixtures are used by name
    POD,
    _Commands,
    _systemd_host,
    host,
)

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_token as job_token
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

KIROCREW = "/home/u/.local/bin/kirocrew"


def test_a_logs_read_ends_within_the_answers_own_bound(
    host: _Commands, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Each command is taken to use its whole timeout: the clock moves by that much."""
    clock = {"now": 1000.0}
    names = {n: getattr(job_mod.time, n) for n in dir(job_mod.time) if not n.startswith("__")}
    names["monotonic"] = lambda: clock["now"]
    monkeypatch.setattr(job_mod, "time", SimpleNamespace(**names))
    recorded = job_mod.run

    def slow(argv: list, *, timeout: float = 600, **kw: Any) -> Any:
        clock["now"] += timeout
        return recorded(argv, timeout=timeout, **kw)

    monkeypatch.setattr(job_mod, "run", slow)
    host.on((KIROCREW, "pod", "logs"), (0, json.dumps({"log": ""}) + "\n", ""))
    began = clock["now"]
    try:
        job_mod.logs(POD, 5)
    except job_mod.JobError as exc:
        assert exc.code == "logs_failed"  # out of seconds is a refusal, never a late answer
    assert clock["now"] - began <= job_mod.ANSWER_WORK_SECS


def test_url_runs_under_the_hosts_own_bound(
    host: _Commands, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    host.on((KIROCREW, "pod", "url"), (0, json.dumps({"port": 6123, "status": "up"}), ""))
    seen: list[float] = []
    recorded = job_mod.run

    def timed(argv: list, *, timeout: float = 600, **kw: Any) -> Any:
        seen.append(timeout)
        return recorded(argv, timeout=timeout, **kw)

    monkeypatch.setattr(job_mod, "run", timed)
    assert job_mod.dispatch("url", [POD]) == {"port": 6123, "status": "up"}
    assert seen and max(seen) <= job_mod.URL_SECS


def _serve(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, secret: str, mint: Any) -> tuple:
    """``serve`` of the token on a port the kernel picks, its mint answered by *mint*."""
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "hostroot"))
    monkeypatch.setattr(job_mod, "HANDOUT_SECS", default_timeout())
    monkeypatch.setattr(job_mod, "kirocrew", lambda: "kirocrew")
    timeouts: list[float] = []

    def run(argv: list, *, timeout: float = 600, **_k: Any) -> subprocess.CompletedProcess:
        timeouts.append(timeout)
        return mint(argv)

    monkeypatch.setattr(job_mod, "run", run)
    made: list[socket.socket] = []

    def make(*args: Any) -> socket.socket:
        made.append(socket.socket(*args))
        return made[-1]

    names = ("AF_INET", "SOCK_STREAM", "SOL_SOCKET", "SO_REUSEADDR", "timeout")
    spelled = {n: getattr(socket, n) for n in names}
    fake = SimpleNamespace(socket=make, **spelled)
    # ``loopback_socket`` builds the listener from the job's ``socket``.
    monkeypatch.setattr(job_token, "socket", fake)
    monkeypatch.setattr(job_mod, "socket", fake)
    out: dict[str, Any] = {"timeouts": timeouts}
    digest = hashlib.sha256(secret.encode()).hexdigest()

    def go() -> None:
        try:
            out["answer"] = job_mod.serve(POD, 0, digest)
        except job_mod.JobError as exc:
            out["error"] = exc.code

    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    marker = os.path.join(job_mod.pod_dir(POD), "handout.json")
    wait_until(lambda: job_mod.read_json(marker).get("phase") == "listening")
    return made[0].getsockname()[1], thread, out


class _Forward:
    def alive(self) -> bool:
        return True


def test_a_refused_mint_is_told_to_the_gateway_at_once(tmp_path, monkeypatch) -> None:
    secret = "ab" * 32
    refused = lambda argv: subprocess.CompletedProcess(argv, 1, "", "no such pod")  # noqa: E731
    port, thread, out = _serve(tmp_path, monkeypatch, secret, refused)
    monkeypatch.setattr(tr, "open_forward", lambda *a: (_Forward(), port))
    monkeypatch.setattr(tr, "close_forward", lambda _p: None)
    with pytest.raises(tr.HostPodError) as caught:
        tr.fetch_token(None, port, secret)
    assert caught.value.code == "token_failed"
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert out["error"] == "token_failed"
    assert out["timeouts"] == [job_mod.TOKEN_MINT_SECS]


def test_the_token_handout_lives_past_its_wait_and_its_mint() -> None:
    launched: list[int] = []
    j = SimpleNamespace(
        **{
            n: getattr(job_mod, n)
            for n in ("HANDOUT_SECS", "TOKEN_MINT_SECS", "ANSWER_WORK_SECS", "SHA_RE")
        }
    )
    j.check = lambda *_a: None
    j.prepare = j.reset_job = j.port_free = lambda *_a: None
    j.stop_job = lambda *_a, **_k: None
    j.pod_dir = lambda _n: "/nowhere"
    j.write_json = lambda *_a: None
    j.read_json = lambda _p: {"phase": "listening"}
    j.launch = lambda _u, _n, secs, _b: launched.append(secs)
    job_token._serve_job(j, "u", POD, "48200", "0" * 64, [])
    assert launched == [job_mod.HANDOUT_SECS + job_mod.TOKEN_MINT_SECS + 30]


def test_an_api_query_goes_on_stdin_never_in_the_arguments(
    host: _Commands, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    fed: list[str] = []
    recorded = job_mod.run

    def run(argv: list, *, input: str = "", **kw: Any) -> Any:
        fed.append(input)
        return recorded(argv, **kw)

    monkeypatch.setattr(job_mod, "run", run)
    envelope = {"name": POD, "method": "GET", "path": "/api/s?q=w", "status": 200, "body": "{}"}
    host.on((KIROCREW, "pod", "api"), (0, json.dumps(envelope), ""))
    assert job_mod.api(POD, "GET", "/api/s?q=private-words")["status"] == 200
    (argv,) = [c for c in host.calls if c[1:3] == ["pod", "api"]]
    assert "private-words" not in " ".join(argv) and "--path-stdin" in argv
    assert fed[-1] == "/api/s?q=private-words\n"


def test_a_host_cli_without_the_stdin_path_refuses_a_query_plainly(
    host: _Commands, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    recorded = job_mod.run
    monkeypatch.setattr(job_mod, "run", lambda argv, *, input="", **kw: recorded(argv, **kw))
    old = (2, "", "kirocrew: error: unrecognized arguments: --path-stdin\n")
    host.on((KIROCREW, "pod", "api"), old)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.api(POD, "GET", "/api/s?q=w")
    assert caught.value.code == "api_failed" and "too old" in caught.value.detail
