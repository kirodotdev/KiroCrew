"""A Windows app backend joins a tree Job at spawn, so its stop reaches every descendant.

The exact-handle drain walks parent PIDs from the pinned root, and a process whose
own parent exited first is out of that walk's reach. A venv's ``Scripts\\python.exe``
is a redirector that runs the base interpreter as its child, so a launcher that
starts its server and exits leaves the server hanging off a parent already gone,
and without a Job every enable or update leaves one more server running after Disable.

``_own_spawned_tree`` pins the suspended root, gives its tree a Job and resumes it;
the drain then ends the Job. The first tests simulate Windows on every host by
pointing ``platform_compat.IS_WINDOWS`` at True and closing the kernel boundary at
the helpers, as ``test_app_backend_launcher_tree_drain.py`` does. The last one
spawns a real root -> intermediate -> server chain on Windows.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from typing import Any

import pytest
from app_backend_helpers import app_env_fixture  # noqa: F401
from app_backend_helpers import _make_app_with_backend

from kiro_crew import member_memory_auth
from kiro_crew import platform_compat as pc
from kiro_crew import session_pid
from kiro_crew.apps.backend_runtime import ports, termination
from kiro_crew.apps.manager import install_app
from kiro_crew.dashboard import token_auth_sessionless
from kiro_crew.testing.wait import wait_until


class _FakeProc:
    def __init__(self, pid: int = 4242, returncode: int | None = None) -> None:
        self.pid = pid
        self.returncode = returncode

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode or 0


def _fake_proc(returncode: int | None = None) -> Any:
    return _FakeProc(returncode=returncode)


@pytest.fixture
def windows_calls(monkeypatch):
    """Simulated Windows: every kernel-facing helper records its call and succeeds."""
    calls: list[tuple[Any, ...]] = []
    outcome = {"pin": True, "job": True, "resume": True, "ours": True}
    monkeypatch.setattr(pc, "IS_WINDOWS", True)

    def pin(pid, start):
        calls.append(("pin", pid, start))
        return outcome["pin"]

    def job(pid):
        calls.append(("job", pid))
        return outcome["job"]

    def resume(pid):
        calls.append(("resume", pid))
        return outcome["resume"]

    def kill_pinned(pid, start, sig):
        calls.append(("kill_pinned", pid, start, sig))
        return True

    def kill_tree(pid, sig):
        calls.append(("kill_tree", pid, sig))

    monkeypatch.setattr(pc, "pin_windows_process_tree", pin)
    monkeypatch.setattr(pc, "assign_windows_tree_job", job)
    monkeypatch.setattr(pc, "resume_process_main_thread", resume)
    monkeypatch.setattr(pc, "kill_process_tree_pinned", kill_pinned)
    monkeypatch.setattr(pc, "kill_process_tree", kill_tree)
    monkeypatch.setattr(pc, "get_ppid", lambda _pid: os.getpid() if outcome["ours"] else 1)
    return calls, outcome


def test_the_root_is_pinned_and_joins_a_job_before_it_is_resumed(windows_calls):
    calls, _ = windows_calls
    assert termination._own_spawned_tree("app", _fake_proc(), "1234") is True
    assert calls == [("pin", 4242, "1234"), ("job", 4242), ("resume", 4242)]


def test_an_unpinned_root_gets_no_job_and_still_runs(windows_calls):
    calls, outcome = windows_calls
    outcome["pin"] = False
    assert termination._own_spawned_tree("app", _fake_proc(), "1234") is True
    assert calls == [("pin", 4242, "1234"), ("resume", 4242)]


def test_no_identity_means_no_pin_and_the_root_still_runs(windows_calls):
    calls, _ = windows_calls
    assert termination._own_spawned_tree("app", _fake_proc(), None) is True
    assert calls == [("resume", 4242)]


def test_a_refused_job_still_resumes_the_root(windows_calls, caplog):
    calls, outcome = windows_calls
    outcome["job"] = False
    with caplog.at_level("WARNING", logger=termination.logger.name):
        assert termination._own_spawned_tree("app", _fake_proc(), "1234") is True
    assert calls[-1] == ("resume", 4242)
    assert "has no tree Job" in caplog.text


def test_a_root_that_cannot_be_resumed_is_killed_and_fails_the_spawn(windows_calls):
    calls, outcome = windows_calls
    outcome["resume"] = False
    assert termination._own_spawned_tree("app", _fake_proc(), "1234") is False
    assert calls[-1] == ("kill_pinned", 4242, "1234", pc.SIGKILL)


def test_a_frozen_pid_that_is_not_our_child_is_never_killed(windows_calls):
    calls, outcome = windows_calls
    outcome["resume"] = False
    outcome["ours"] = False
    assert termination._own_spawned_tree("app", _fake_proc(), "1234") is True
    assert not any(call[0].startswith("kill") for call in calls)


def test_a_root_that_already_exited_needs_no_resume(windows_calls):
    calls, outcome = windows_calls
    outcome["resume"] = False
    assert termination._own_spawned_tree("app", _fake_proc(returncode=0), "1234") is True
    assert not any(call[0].startswith("kill") for call in calls)


def test_posix_touches_nothing(monkeypatch):
    monkeypatch.setattr(pc, "IS_WINDOWS", False)

    def refuse(*_a: Any) -> bool:
        raise AssertionError("no Windows helper may run on POSIX")

    for name in (
        "pin_windows_process_tree",
        "assign_windows_tree_job",
        "resume_process_main_thread",
    ):
        monkeypatch.setattr(pc, name, refuse)
    assert termination._own_spawned_tree("app", _fake_proc(), None) is True


def test_a_start_drains_the_exited_record_it_replaces_before_spawning(monkeypatch):
    """Otherwise the exited root's pinned tree, and any server it left, outlives the record."""
    from kiro_crew.apps import backend as bmod

    calls: list[Any] = []
    monkeypatch.setattr(pc, "IS_WINDOWS", True)

    def kill_pinned(pid, start, sig):
        calls.append(("kill_pinned", pid, start, sig))
        return True

    @contextlib.contextmanager
    def flock(_name):
        calls.append("flock held")
        yield
        calls.append("flock released")

    def body(_name, _manifest):
        calls.append("body")

    monkeypatch.setattr(pc, "kill_process_tree_pinned", kill_pinned)
    monkeypatch.setattr(bmod, "app_backend_lifecycle_flock", flock)
    monkeypatch.setattr(bmod, "_start_app_backend_body", body)
    manifest = SimpleNamespace(backend=SimpleNamespace(entryPoint="server.py"))
    monkeypatch.setattr(bmod, "get_app_manifest", lambda _name: manifest)
    exited = bmod.AppProcess(
        app_name="tree-app", pid=4242, proc=_fake_proc(returncode=0), pid_start_time="1234"
    )
    try:
        with bmod._lock:
            bmod._processes["tree-app"] = exited
        assert bmod.start_app_backend("tree-app") is None
    finally:
        with bmod._lock:
            bmod._processes.pop("tree-app", None)
            bmod._allocated_ports.pop("tree-app", None)
            bmod._lifecycle_generation.pop("tree-app", None)
    assert calls == [
        "flock held",
        ("kill_pinned", 4242, "1234", pc.SIGTERM),
        "body",
        "flock released",
    ]


def test_a_published_record_already_carries_the_pinned_root_identity(
    app_env, tmp_path, monkeypatch
):
    """A stop that pops the record before its pidfile row lands must drain the pinned tree.

    The second identity probe failing must not erase the identity either.
    """
    from kiro_crew.apps import backend as bmod

    name = "pinned-app"
    install_app(_make_app_with_backend(tmp_path, name))
    seen: list[str | None] = []

    def record(app_name, *_a, **_k):
        # What a stop popping the record at this moment would hand the tree drain.
        seen.append(bmod._processes[app_name].pid_start_time)
        return None

    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(bmod, "wrap_argv", lambda argv, **_k: (list(argv), None))
    monkeypatch.setattr(bmod, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(bmod, "popen_limited", lambda *_a, **_k: _fake_proc())
    monkeypatch.setattr(bmod, "_proc_start_time", lambda _pid: "ST-ROOT")
    monkeypatch.setattr(bmod, "_own_spawned_tree", lambda *_a: True, raising=False)
    monkeypatch.setattr(bmod, "_survived_spawn", lambda _proc, _port: True)
    monkeypatch.setattr(bmod, "_record_app_pid", record)
    monkeypatch.setattr(bmod, "_start_health_supervisor", lambda _ap, _hc: None)
    try:
        ap = bmod.start_app_backend(name)
    finally:
        with bmod._lock:
            bmod._processes.pop(name, None)
            bmod._allocated_ports.pop(name, None)
            bmod._lifecycle_generation.pop(name, None)
    assert seen == ["ST-ROOT"]
    assert ap is not None
    assert ap.pid_start_time == "ST-ROOT"


# The root stays until its stdin closes.
_ROOT = textwrap.dedent("""
    import subprocess, sys
    subprocess.run([sys.executable, "-I", "-S", "-B", sys.argv[1] + "/intermediate.py", sys.argv[1]],
                   stdin=subprocess.DEVNULL)
    sys.stdin.read()
    """)
_INTERMEDIATE = textwrap.dedent("""
    import json, os, subprocess, sys
    child = subprocess.Popen(
        [sys.executable, "-I", "-S", "-B", sys.argv[1] + "/server.py"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    with open(sys.argv[1] + "/server.json", "w", encoding="utf-8") as fh:
        json.dump({"pid": child.pid, "parent": os.getpid()}, fh)
    """)
# Bounded so a failed stop cannot leave it running past the test run.
_SERVER = "import time\ntime.sleep(120)\n"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows process trees")
def test_a_server_whose_parent_exited_first_is_ended_by_the_drain(tmp_path, monkeypatch):
    """Until then its session-less call is the app's, before and after the root exits."""
    peers: set[int] = set()
    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", lambda *_a: peers)
    monkeypatch.setattr(pc, "_WINDOWS_TREE_ADMISSIONS", set())
    monkeypatch.setattr(pc, "_PENDING_WINDOWS_TREE_CLEANUPS", {})
    monkeypatch.setattr(session_pid, "config_dir", lambda: tmp_path)
    for name, body in (
        ("root.py", _ROOT),
        ("intermediate.py", _INTERMEDIATE),
        ("server.py", _SERVER),
    ):
        (tmp_path / name).write_text(body, encoding="utf-8")
    python = getattr(sys, "_base_executable", sys.executable)
    proc = ports._attributed_spawn(
        "app",
        lambda: subprocess.Popen(
            [python, "-I", "-S", "-B", str(tmp_path / "root.py"), str(tmp_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=tmp_path,
            creationflags=pc.CREATE_NEW_PROCESS_GROUP
            | pc._SUBPROCESS_NO_WINDOW
            | pc.CREATE_SUSPENDED,
        ),
    )
    server: tuple[int, str] | None = None
    try:
        start = termination._proc_start_time(proc.pid)
        assert start is not None
        assert termination._own_spawned_tree("app", proc, start) is True
        row = wait_until(
            lambda: json.loads((tmp_path / "server.json").read_text(encoding="utf-8")),
            ignoring=(FileNotFoundError, json.JSONDecodeError),
        )
        token = pc.process_start_time(row["pid"])
        assert token is not None
        server = (row["pid"], token)
        # The intermediate is gone, so the parent-PID walk from the root cannot
        # reach the server: only the Job can.
        wait_until(lambda: pc.process_start_time(row["parent"]) is None)
        peers.add(server[0])
        assert not ports._pid_is_self_or_descendant_of(server[0], proc.pid)
        assert token_auth_sessionless._caller_placement(None) == "app"
        assert ports.spawned_child_app(os.getpid()) is None

        proc.stdin.close()
        proc.wait(timeout=60)
        assert token_auth_sessionless._caller_placement(None) == "app"

        assert termination._drain_exited_root_tree("app", proc, start, None) is True

        wait_until(lambda: pc.process_start_time(server[0]) != server[1])
        assert not pc._WINDOWS_TREE_ADMISSIONS
        assert ports.spawned_child_app(os.getpid()) is None
        assert proc not in ports._spawned_job_roots
    finally:
        proc.stdin.close()
        if server is not None and pc.process_start_time(server[0]) == server[1]:
            pc.kill_pid_pinned(server[0], server[1], pc.SIGKILL)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=60)
