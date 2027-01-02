"""Lost ancestry cannot turn an isolated process into a host owner.

The process trees and kernel responses here are synthetic, except one
Windows-only test that starts three short-lived Python processes of its own to
run the real ancestry walk. No process detaches, enters a namespace, starts a
gateway or mints an owner token.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_crew import member_memory_auth as auth
from kiro_crew import platform_compat as pc
from kiro_crew.testing.ids import UNALLOCATABLE_PID

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.fixture
def provenance(tmp_path, monkeypatch):
    parent = {42: 1, 45: 42}
    namespaces = {100: "host", 42: "runtime", 45: "runtime"}
    # The owner belongs to the synthetic process tree, independent of pytest's PID.
    monkeypatch.setattr(auth, "os", SimpleNamespace(**{**vars(os), "getpid": lambda: 100}))
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="linux", modules=sys.modules))
    monkeypatch.setattr(auth, "_request_peer_pid", lambda request: 45)
    monkeypatch.setattr(pc, "get_ppid", lambda pid: parent.get(pid, 1))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: f"start-{pid}")
    monkeypatch.setattr(
        pc, "process_namespaces_match", lambda pid, other: namespaces[pid] == namespaces[other]
    )
    request = {"internal_auth": True}
    request = SimpleNamespace(get=request.get, headers={})
    return SimpleNamespace(parent=parent, namespaces=namespaces, request=request, home=tmp_path)


def test_unowned_host_keeps_v1_and_owner_bootstrap(provenance):
    provenance.parent[45] = 1
    provenance.namespaces[45] = "host"
    assert auth.local_owner_bootstrap_allowed(provenance.request)


def _register_spawned_backend(monkeypatch, pid, *, name="crew-tunnel", live=True, adopted=False):
    """Make *pid* the gateway's own app-backend record for *name*."""
    from kiro_crew.apps import backend as apps_backend

    record = apps_backend.AppProcess(
        app_name=name,
        pid=pid,
        proc=None if adopted else SimpleNamespace(poll=lambda: None if live else 0),
        adopted_pids=[pid] if adopted else [],
    )
    monkeypatch.setattr(apps_backend, "_processes", {name: record})


def test_a_sandboxed_app_backend_still_bootstraps_the_owner(provenance, monkeypatch):
    """Every app backend gets its own namespace, so the match can never hold."""
    assert auth._verified_host_process(45) is False
    assert not auth.local_owner_bootstrap_allowed(provenance.request)

    _register_spawned_backend(monkeypatch, 45)
    assert auth.local_owner_bootstrap_allowed(provenance.request)


def test_an_adopted_backend_is_not_owner_provenance(provenance, monkeypatch):
    """We hold no handle, so that pid is another supervisor's to vouch for."""
    _register_spawned_backend(monkeypatch, 45, adopted=True)
    assert not auth.local_owner_bootstrap_allowed(provenance.request)


def test_an_exited_backend_is_not_owner_provenance(provenance, monkeypatch):
    """A reaped pid can already belong to something else."""
    _register_spawned_backend(monkeypatch, 45, live=False)
    assert not auth.local_owner_bootstrap_allowed(provenance.request)


def test_unknown_namespace_identity_never_grants_owner(provenance, monkeypatch):
    monkeypatch.setattr(pc, "process_namespaces_match", lambda *args: None)
    monkeypatch.setattr(
        pc, "process_mount_namespaces_match_without_user_namespaces", lambda *args: None
    )
    assert not auth.local_owner_bootstrap_allowed(provenance.request)


@pytest.mark.parametrize("fallback,expected", [(True, True), (False, False), (None, False)])
def test_a_kernel_without_user_namespaces_admits_only_a_shared_mount_view(
    provenance, monkeypatch, fallback, expected
):
    """The mount-only answer decides only when the full comparison is unknown."""
    monkeypatch.setattr(pc, "process_namespaces_match", lambda *args: None)
    calls = []

    def mount_only(pid, other):
        calls.append((pid, other))
        return fallback

    monkeypatch.setattr(pc, "process_mount_namespaces_match_without_user_namespaces", mount_only)
    assert auth._verified_host_process(45) is expected
    assert auth.local_owner_bootstrap_allowed(provenance.request) is expected
    assert calls[0] == (45, 100)

    monkeypatch.setattr(pc, "process_namespaces_match", lambda *args: False)
    calls.clear()
    assert not auth.local_owner_bootstrap_allowed(provenance.request)
    assert calls == []


@pytest.mark.parametrize("sandboxed,expected", [(True, False), (False, True), (None, False)])
def test_macos_unknown_ancestry_needs_positive_unsandboxed_state(
    provenance, monkeypatch, sandboxed, expected
):
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pc, "process_is_sandboxed", lambda pid: sandboxed)
    provenance.parent[45] = 1
    assert auth.local_owner_bootstrap_allowed(provenance.request) is expected


def test_unknown_platform_refuses(provenance, monkeypatch):
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="unsupported"))
    assert auth.local_owner_bootstrap_allowed(provenance.request) is False


_AGENT = UNALLOCATABLE_PID  # a live agent runtime the gateway (pid 100) started
_SHELL = UNALLOCATABLE_PID + 1  # a process between the agent and the peer


@pytest.fixture
def windows_peer(provenance, monkeypatch):
    """Peer 45 on Windows, a child of gateway 100; agent runtime _AGENT is its sibling.

    ``parents`` is the Toolhelp snapshot and ``starts`` the creation times
    (decimal FILETIME text, so the shared start-order rule orders them).
    ``in_job`` is what the agent job answers per pid.
    """
    from kiro_crew import session_pid_tracking, windows_agent_job

    state = SimpleNamespace(
        parents={45: 100, _AGENT: 100, 100: 1},
        starts={1: "10", 100: "20", _AGENT: "30", _SHELL: "35", 45: "40"},
        shield=set(),
        spawned={_AGENT: "30"},
        in_job={},
    )
    # ``modules`` too: the backend registry leg asks whether the registry is loaded.
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="win32", modules=sys.modules))
    # Nothing may open the peer's token: an elevated owner terminal refuses it.
    monkeypatch.setattr(pc, "process_owner_sid", Mock(side_effect=AssertionError("token read")))
    monkeypatch.setattr(windows_agent_job, "contains", lambda pid: state.in_job.get(pid, False))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: state.starts.get(pid))
    monkeypatch.setattr(pc, "_windows_process_parent_map", lambda: dict(state.parents))
    monkeypatch.setattr(session_pid_tracking, "_protected_pids", lambda: set(state.shield))
    monkeypatch.setattr(session_pid_tracking, "live_agent_roots", lambda: dict(state.spawned))
    state.request = provenance.request
    return state


def test_windows_admits_a_process_outside_every_agent(windows_peer):
    """The dashboard terminal's shell or a managed-environment ssh ProxyCommand.

    Both are gateway children outside every agent runtime's tree, so the owner
    CLI they run still mints.
    """
    assert auth.local_owner_bootstrap_provenance(windows_peer.request) == (
        auth.LocalOwnerProvenance(basis="win32-outside-agents")
    )


@pytest.mark.parametrize("member", [True, None], ids=["member", "unreadable"])
def test_windows_refuses_an_agent_job_member_whose_parent_exited(windows_peer, member):
    """The helper between the agent and the peer exited, so no parent link is left."""
    windows_peer.parents[45] = _SHELL  # _SHELL is gone from the snapshot
    windows_peer.in_job[45] = member
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_admits_the_gateway_itself(windows_peer, monkeypatch):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda request: 100)
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is True


@pytest.mark.parametrize("depth", ["child", "grandchild"])
def test_windows_refuses_a_process_inside_an_agent_tree(windows_peer, depth):
    if depth == "child":
        windows_peer.parents[45] = _AGENT
    else:
        windows_peer.parents.update({45: _SHELL, _SHELL: _AGENT})
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_refuses_the_agent_runtime_itself(windows_peer, monkeypatch):
    monkeypatch.setattr(auth, "_request_peer_pid", lambda request: _AGENT)
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_refuses_a_shell_under_a_sweep_shielded_runtime(windows_peer):
    windows_peer.spawned = {}
    windows_peer.shield = {_AGENT}
    windows_peer.parents[45] = _AGENT
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_refuses_a_shell_under_a_live_script_cron(windows_peer, monkeypatch):
    """A cron body is agent-writable, so a live script cron child is an agent root."""
    from kiro_crew import cron_script

    windows_peer.spawned = {}
    windows_peer.parents[45] = _AGENT
    live = SimpleNamespace(pid=_AGENT, poll=lambda: None)
    monkeypatch.setattr(cron_script, "_RUNNING_PROCS", {"job": live})
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_skips_a_script_cron_that_has_exited(windows_peer, monkeypatch):
    from kiro_crew import cron_script

    windows_peer.spawned = {}
    windows_peer.parents[45] = _AGENT
    done = SimpleNamespace(pid=_AGENT, poll=lambda: 0)
    monkeypatch.setattr(cron_script, "_RUNNING_PROCS", {"job": done})
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is True


def test_windows_refuses_under_an_agent_process_whose_creation_time_is_unreadable(windows_peer):
    """An agent's intermediate that denies query access does not hide its children."""
    windows_peer.parents.update({45: _SHELL, _SHELL: _AGENT})
    del windows_peer.starts[_SHELL]
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_refuses_a_child_created_in_the_same_tick_as_its_agent_parent(windows_peer):
    windows_peer.parents.update({45: _SHELL, _SHELL: _AGENT})
    windows_peer.starts[45] = windows_peer.starts[_SHELL]
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_a_recycled_parent_number_ends_the_walk(windows_peer):
    """The peer's real parent exited and a younger agent took its number."""
    windows_peer.parents[45] = _AGENT
    windows_peer.starts[_AGENT] = windows_peer.spawned[_AGENT] = "50"
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is True


def test_windows_a_root_with_another_creation_time_is_not_that_agent(windows_peer):
    windows_peer.parents[45] = _AGENT
    windows_peer.spawned = {_AGENT: "25"}
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is True


def test_windows_refuses_when_the_peer_creation_time_is_unreadable(windows_peer):
    del windows_peer.starts[45]
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_refuses_when_the_process_table_is_unreadable(windows_peer, monkeypatch):
    def unreadable():
        raise OSError("Windows process snapshot creation failed")

    monkeypatch.setattr(pc, "_windows_process_parent_map", unreadable)
    assert auth.local_owner_bootstrap_allowed(windows_peer.request) is False


def test_windows_admits_a_spawned_app_backend_by_name(windows_peer, monkeypatch):
    windows_peer.parents[45] = _AGENT
    _register_spawned_backend(monkeypatch, 45)
    provenance = auth.local_owner_bootstrap_provenance(windows_peer.request)
    assert provenance.basis == "spawned-app"


def test_agent_roots_are_recorded_at_spawn_and_dropped_once_gone(monkeypatch):
    from kiro_crew import session_pid_tracking as spt

    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    starts = {70: "start-70", 71: "start-71"}
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: starts.get(pid))
    monkeypatch.setattr(pc, "pid_exists", lambda pid: pid in starts)
    spt._record_agent_root(70, "start-70")
    spt._record_agent_root(71, "start-71")
    assert spt.live_agent_roots() == {70: "start-70", 71: "start-71"}
    starts[71] = "a recycled number"
    assert spt.live_agent_roots() == {70: "start-70"}
    assert 71 not in spt._AGENT_ROOTS


def test_a_late_tracker_does_not_replace_a_live_successor(monkeypatch):
    from kiro_crew import session_pid_tracking as spt

    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: "successor")
    spt._record_agent_root(70, "successor")
    spt._record_agent_root(70, "predecessor")
    spt._record_agent_root(70, None)
    assert spt._AGENT_ROOTS == {70: "successor"}


def test_a_root_pruned_by_a_concurrent_reader_is_not_an_error(monkeypatch):
    from kiro_crew import session_pid_tracking as spt

    monkeypatch.setattr(spt, "_AGENT_ROOTS", {70: None})

    def gone(pid):
        spt._AGENT_ROOTS.clear()  # the other reader removed it first
        return False

    monkeypatch.setattr(pc, "pid_exists", gone)
    assert spt.live_agent_roots() == {}


def test_an_unreadable_identity_of_a_live_root_keeps_it(monkeypatch):
    from kiro_crew import session_pid_tracking as spt

    monkeypatch.setattr(spt, "_AGENT_ROOTS", {70: "start-70"})
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: None)
    monkeypatch.setattr(pc, "pid_exists", lambda pid: True)
    assert spt.live_agent_roots() == {70: "start-70"}


#: The real-process Windows tests run one after another on one worker, so their
#: interpreter starts never overlap each other.
_REAL_WINDOWS = pytest.mark.xdist_group(name="real_windows_owner_processes")
#: Every wait on a probe process stays well under the suite's 120 s test timeout,
#: so a stalled probe fails the test and its cleanup still runs.
_PROBE_SECS = 45
_REAP_SECS = 15


def _first_line(proc: subprocess.Popen) -> str:
    """The first line *proc* prints, or a test failure after ``_PROBE_SECS``."""

    lines: list[str] = []
    reader = threading.Thread(target=lambda: lines.append(proc.stdout.readline()), daemon=True)
    reader.start()
    reader.join(_PROBE_SECS)
    assert lines and lines[0].strip(), "the probe printed nothing in time"
    return lines[0]


@_REAL_WINDOWS
@pytest.mark.skipif(
    sys.platform != "win32",
    reason="runs the real Toolhelp walk; the Windows shard runs it",
)
def test_windows_real_process_tree_refuses_under_an_agent_and_admits_beside_it(monkeypatch):
    """Real processes on Windows: a stand-in agent's child is refused, a sibling is not."""
    from kiro_crew import session_pid_tracking as spt
    from kiro_crew import windows_agent_job

    grandchild = "import time; time.sleep(60)"
    agent_program = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    agent = subprocess.Popen(
        [sys.executable, "-c", agent_program],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    sibling = subprocess.Popen([sys.executable, "-c", grandchild])
    shell_pid = None
    try:
        shell_pid = int(_first_line(agent))
        monkeypatch.setattr(spt, "live_agent_roots", lambda: {agent.pid: None})
        monkeypatch.setattr(spt, "_protected_pids", lambda: set())
        assert auth._windows_host_process(shell_pid) is False
        assert auth._windows_host_process(agent.pid) is False
        assert auth._windows_host_process(sibling.pid) is True, (
            windows_agent_job.contains(sibling.pid),
            auth._windows_inside_agent_tree(sibling.pid, {agent.pid: None}),
        )
    finally:
        if shell_pid is not None:
            pc.kill_pid(shell_pid)
        for proc in (agent, sibling):
            proc.kill()
            proc.wait(timeout=_REAP_SECS)


@_REAL_WINDOWS
@pytest.mark.skipif(
    sys.platform != "win32",
    reason="runs real nested Job objects; the Windows shard runs it",
)
def test_windows_real_gateway_inside_a_job_still_contains_every_agent(monkeypatch):
    """A gateway that itself runs in a Job (a pod) adds two agents to its agent job.

    The stand-in gateway is put in a Job first, then creates its own agent job and
    adds two suspended children, each followed by a resource-ceiling job that
    nests inside it, as ``finish_suspended_spawn`` does. Windows only accepts a
    process into a job that is empty or nested below its current one, so this
    is the case that would fail if the order were wrong.
    """
    from conftest_resets_agent_roots import REAL_JOIN

    from kiro_crew import windows_agent_job

    gateway_program = (
        "import subprocess, sys\n"
        "from kiro_crew import platform_compat as pc, windows_agent_job as job\n"
        "results = []\n"
        "for _ in range(2):\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'pass'],"
        " creationflags=pc.CREATE_SUSPENDED)\n"
        "    joined = job.join(child.pid)\n"
        "    ceiling = pc.apply_job_limits(child.pid, max_procs=64,"
        " max_memory_bytes=512 * 1024 * 1024)\n"
        "    member = job.contains(child.pid)\n"
        "    pc.resume_process_main_thread(child.pid)\n"
        "    child.wait(timeout=20)\n"
        "    results.append((joined, ceiling, member))\n"
        # Detached streams: the sleeper outlives this stand-in, and an inherited
        # pipe would keep the test's read of the stand-in's output open.
        "sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
        " stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,"
        " creationflags=pc.CREATE_SUSPENDED)\n"
        "job.join(sleeper.pid)\n"
        "pc.resume_process_main_thread(sleeper.pid)\n"
        "print(results, flush=True)\n"
        "print(sleeper.pid, flush=True)\n"
    )
    gateway = subprocess.Popen(
        [sys.executable, "-c", gateway_program],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        creationflags=pc.CREATE_SUSPENDED,
    )
    try:
        # The test's own agent job stands in for the pod's job around the gateway.
        monkeypatch.setattr(windows_agent_job, "join", REAL_JOIN[0])
        assert windows_agent_job.join(gateway.pid) is True
        assert pc.resume_process_main_thread(gateway.pid)
        out, err = gateway.communicate(timeout=_PROBE_SECS)  # flake-ok: real probe, bounded
    finally:
        if gateway.poll() is None:
            gateway.kill()
            gateway.wait(timeout=_REAP_SECS)
    assert gateway.returncode == 0, err
    results, sleeper = out.strip().splitlines()
    assert results == "[(True, True, True), (True, True, True)]", (out, err)
    sleeper_pid = int(sleeper)
    child = None
    try:
        # The job is not kill-on-close: the agent process outlives its gateway.
        assert pc.pid_exists(sleeper_pid), "an agent process ended with its gateway"
        # The next gateway (this process, with no job yet) makes its own empty
        # job, which accepts a new agent even one already in another job.
        monkeypatch.setattr(windows_agent_job, "_JOB", [])
        child = subprocess.Popen(
            [sys.executable, "-c", "pass"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=pc.CREATE_SUSPENDED,
        )
        assert pc.apply_job_limits(child.pid, max_procs=64, max_memory_bytes=512 * 1024 * 1024)
        assert windows_agent_job.join(child.pid) is True
        assert windows_agent_job.contains(child.pid) is True
        assert pc.resume_process_main_thread(child.pid)
        child.wait(timeout=_REAP_SECS)
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=_REAP_SECS)
        with contextlib.suppress(ProcessLookupError, OSError):
            pc.kill_pid(sleeper_pid)


@_REAL_WINDOWS
@pytest.mark.skipif(
    sys.platform != "win32",
    reason="runs the real Job object; the Windows shard runs it",
)
def test_windows_real_agent_job_keeps_an_orphan(monkeypatch):
    """Real processes on Windows: a helper starts a child and exits, the child is still refused."""
    from conftest_resets_agent_roots import REAL_JOIN

    from kiro_crew import session_pid_tracking as spt
    from kiro_crew import windows_agent_job

    monkeypatch.setattr(windows_agent_job, "join", REAL_JOIN[0])
    grandchild = "import time; time.sleep(60)"
    helper = (
        "import subprocess, sys\n"
        f"p = subprocess.Popen([sys.executable, '-c', {grandchild!r}],"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print(p.pid, flush=True)\n"
    )
    agent_program = (
        "import subprocess, sys, time\n"
        f"h = subprocess.run([sys.executable, '-c', {helper!r}], capture_output=True, text=True)\n"
        "print(h.stdout.strip(), flush=True)\n"
        "time.sleep(60)\n"
    )
    agent = subprocess.Popen(
        [sys.executable, "-c", agent_program],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        creationflags=pc.CREATE_SUSPENDED,
    )
    sibling = subprocess.Popen([sys.executable, "-c", grandchild])
    orphan_pid = None
    try:
        assert windows_agent_job.join(agent.pid) is True
        assert pc.resume_process_main_thread(agent.pid)
        orphan_pid = int(_first_line(agent))
        monkeypatch.setattr(spt, "live_agent_roots", lambda: {agent.pid: None})
        monkeypatch.setattr(spt, "_protected_pids", lambda: set())
        assert windows_agent_job.contains(orphan_pid) is True
        assert auth._windows_inside_agent_tree(orphan_pid, {agent.pid: None}) is False
        assert auth._windows_host_process(orphan_pid) is False
        assert windows_agent_job.contains(sibling.pid) is False
        assert auth._windows_host_process(sibling.pid) is True
    finally:
        if orphan_pid is not None:
            with contextlib.suppress(ProcessLookupError):
                pc.kill_pid(orphan_pid)
        for proc in (agent, sibling):
            proc.kill()
            proc.wait(timeout=_REAP_SECS)


def test_an_agent_runtime_joins_the_agent_job_before_its_ceiling(monkeypatch):
    from kiro_crew import windows_agent_job
    from kiro_crew.acp import client as acp_client

    calls = []
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(pc, "get_ppid", lambda pid: os.getpid())
    monkeypatch.setattr(pc, "resume_process_main_thread", lambda pid: True)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: calls.append(("join", pid)) or True)
    # Through the facade, which writes the patch into every module holding the name.
    monkeypatch.setattr(
        acp_client,
        "apply_windows_resource_ceiling",
        lambda pid, **_kw: calls.append(("ceiling", pid)),
    )
    acp_client.finish_suspended_spawn(SimpleNamespace(), _AGENT, label="agent")
    assert calls == [("join", _AGENT), ("ceiling", _AGENT)]


def test_an_agent_runtime_that_cannot_join_the_agent_job_never_runs(monkeypatch):
    """Killed unresumed with an AcpError, so no orphan of it can escape both checks."""
    from kiro_crew import windows_agent_job
    from kiro_crew.acp import client as acp_client

    calls = []
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(pc, "get_ppid", lambda pid: os.getpid())
    monkeypatch.setattr(
        pc, "resume_process_main_thread", lambda pid: calls.append("resume") or True
    )
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: False)
    monkeypatch.setattr(acp_client, "apply_windows_resource_ceiling", lambda pid, **_kw: None)
    process = SimpleNamespace(kill=lambda: calls.append("kill"))
    with pytest.raises(acp_client.AcpError):
        acp_client.finish_suspended_spawn(process, _AGENT, label="agent")
    assert calls == ["kill"]


@pytest.mark.parametrize("joins", [True, False], ids=["joined", "refused"])
def test_a_suspended_script_cron_child_joins_the_agent_job_before_it_runs(monkeypatch, joins):
    """A cron child is resumed only once it is in the job; otherwise it never runs."""
    from kiro_crew import cron_script, windows_agent_job

    calls = []
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: calls.append(("join", pid)) or joins)
    monkeypatch.setattr(
        pc, "resume_process_main_thread", lambda pid: calls.append(("resume", pid)) or True
    )
    monkeypatch.setattr(windows_agent_job, "may_be_running", lambda pid: True)  # a live child
    child = SimpleNamespace(pid=_AGENT, kill=lambda: calls.append(("kill", _AGENT)))
    cron_script._finish_spawn(None, child)
    expected = "resume" if joins else "kill"
    assert calls == [("join", _AGENT), (expected, _AGENT)]


def test_a_windows_script_cron_is_spawned_suspended(monkeypatch):
    """Both cron spawn sites ask for the flag that matches the containment step."""
    from kiro_crew import cron_script

    source = Path(cron_script.__file__).read_text(encoding="utf-8")
    # The script path uses the flag its tree Job resumes from; the command path the
    # containment step's own flag.
    assert source.count("_suspended_creation_flag()") == 1
    assert source.count("| platform_compat.CREATE_SUSPENDED") == 1
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    assert cron_script._suspended_creation_flag() == 0
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    assert cron_script._suspended_creation_flag() == pc.CREATE_SUSPENDED


class _AsyncChild:
    def __init__(self, calls):
        self.pid, self.calls = _AGENT, calls

    def kill(self):
        self.calls.append("kill")

    async def wait(self):
        self.calls.append("wait")


@pytest.mark.parametrize("joins", [True, False], ids=["joined", "refused"])
def test_a_suspended_gateway_child_runs_only_inside_the_agent_job(monkeypatch, joins):
    """A Task Runner test command or script hook: resumed once in the job, else killed unrun."""
    from kiro_crew import windows_agent_job

    calls = []
    monkeypatch.setattr(windows_agent_job, "suspended_flag", lambda: 4)
    monkeypatch.setattr(windows_agent_job, "may_be_running", lambda pid: True)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: calls.append("join") or joins)
    monkeypatch.setattr(pc, "resume_process_main_thread", lambda pid: calls.append("resume") or 1)
    child = _AsyncChild(calls)
    if joins:
        asyncio.run(windows_agent_job.contain_async_child(child))
        assert calls == ["join", "resume"]
    else:
        with pytest.raises(OSError):
            asyncio.run(windows_agent_job.contain_async_child(child))
        assert calls == ["join", "kill", "wait"]


def test_a_child_spawned_without_the_suspended_flag_is_left_alone(monkeypatch):
    from kiro_crew import windows_agent_job

    calls = []
    monkeypatch.setattr(windows_agent_job, "suspended_flag", lambda: 0)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: calls.append("join") or True)
    asyncio.run(windows_agent_job.contain_async_child(_AsyncChild(calls)))
    assert calls == []


@pytest.mark.parametrize(
    "module,flag,spawns",
    [
        ("kiro_crew.task_executor", "windows_agent_job.suspended_flag()", 1),
        # Its tree Job resumes the hook after the agent job join.
        ("kiro_crew.hook_runtime.script_hooks", "| platform_compat.CREATE_SUSPENDED", 2),
    ],
)
def test_test_commands_and_script_hooks_start_suspended_and_join_the_agent_job(
    module, flag, spawns
):
    """Both run agent-influenced code outside an agent runtime, so both are contained."""
    import importlib

    source = Path(importlib.import_module(module).__file__).read_text(encoding="utf-8")
    assert source.count(flag) == spawns
    assert source.count("await windows_agent_job.contain_async_child(") == 1


def test_a_cron_child_already_gone_is_left_to_report_its_own_exit(monkeypatch):
    from kiro_crew import cron_script, windows_agent_job

    calls = []
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: False)
    monkeypatch.setattr(pc, "pid_exists", lambda pid: False)
    cron_script._finish_spawn(None, SimpleNamespace(pid=_AGENT, kill=lambda: calls.append("kill")))
    assert calls == []


def test_an_unconfirmed_agent_pid_that_names_no_process_is_left_to_the_handshake(monkeypatch):
    """A mocked or already-exited spawn: nothing runs outside the job, so no error."""
    from kiro_crew.acp import client as acp_client

    calls = []
    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(pc, "get_ppid", lambda pid: -1)
    monkeypatch.setattr(pc, "pid_exists", lambda pid: False)
    monkeypatch.setattr(pc, "resume_process_main_thread", lambda pid: True)
    monkeypatch.setattr(acp_client, "apply_windows_resource_ceiling", lambda pid, **_kw: None)
    acp_client.finish_suspended_spawn(
        SimpleNamespace(kill=lambda: calls.append("kill")), _AGENT, label="agent"
    )
    assert calls == []


def test_the_agent_job_fails_closed_when_windows_cannot_answer(monkeypatch):
    """Every Windows call failing (here: no kernel32 at all) reads as refused or unknown."""
    from conftest_resets_agent_roots import REAL_JOIN

    from kiro_crew import windows_agent_job

    monkeypatch.setattr(pc, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_agent_job, "_kernel32", Mock(side_effect=OSError("no kernel32")))
    assert REAL_JOIN[0](70) is False
    assert windows_agent_job.contains(70) is None


@pytest.mark.parametrize("pid,alive,expected", [(70, True, True), (70, False, False)])
def test_a_real_windows_pid_may_be_running_until_proven_gone(monkeypatch, pid, alive, expected):
    from kiro_crew import windows_agent_job

    monkeypatch.setattr(pc, "pid_exists", lambda value: alive)
    assert windows_agent_job.may_be_running(pid) is expected


def test_the_agent_root_roster_is_windows_only(monkeypatch):
    """Only the Windows owner-token check reads and prunes it, so elsewhere nothing is kept."""
    from kiro_crew import session_pid_tracking as spt

    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    spt._record_agent_root(70, "start-70")
    assert spt._AGENT_ROOTS == {}


def test_the_agent_job_is_inert_off_windows(monkeypatch):
    from conftest_resets_agent_roots import REAL_JOIN

    from kiro_crew import windows_agent_job

    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    assert REAL_JOIN[0](_AGENT) is False
    assert windows_agent_job.contains(_AGENT) is False
    assert windows_agent_job.suspended_flag() == 0


@pytest.mark.parametrize("different", [None, "user", "mnt"])
def test_namespace_comparison_checks_both_kernel_identities(monkeypatch, different):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: f"start-{pid}")
    reads = []

    def path(name):
        reads.append(name)
        inode = 2 if name == f"/proc/45/ns/{different}" else 1
        return SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=4, st_ino=inode))

    monkeypatch.setattr(pc, "Path", path)
    assert pc.process_namespaces_match(45, 42) is (different is None)
    assert set(reads) == {f"/proc/{pid}/ns/{ns}" for pid in (45, 42) for ns in ("user", "mnt")}


@pytest.mark.parametrize("failure", ["denied", "missing", "recycled"])
def test_namespace_probe_failure_is_unknown(monkeypatch, failure):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="linux"))
    starts = iter(["before", "reference", "after", "reference"])
    monkeypatch.setattr(
        pc, "get_process_start_id", lambda pid: next(starts) if failure == "recycled" else "start"
    )

    def stat():
        if failure == "denied":
            raise PermissionError
        if failure == "missing":
            raise FileNotFoundError
        return SimpleNamespace(st_dev=4, st_ino=1)

    monkeypatch.setattr(pc, "Path", lambda name: SimpleNamespace(stat=stat))
    assert pc.process_namespaces_match(45, 42) is None


@pytest.mark.parametrize(
    "kernel,expected",
    [
        ("no-userns", True),
        ("no-userns-other-mnt", False),
        ("userns", None),
        ("userns-denied", None),
        ("recycled", None),
    ],
)
def test_mount_only_fallback_needs_a_kernel_without_user_namespaces(monkeypatch, kernel, expected):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="linux"))
    starts = iter(["before", "reference", "after", "reference"])
    monkeypatch.setattr(
        pc, "get_process_start_id", lambda pid: next(starts) if kernel == "recycled" else "start"
    )

    def path(name):
        def stat():
            if name.endswith("/ns/user"):
                if kernel == "userns-denied":
                    raise PermissionError
                if kernel != "userns":
                    raise FileNotFoundError
            inode = 2 if kernel == "no-userns-other-mnt" and name == "/proc/45/ns/mnt" else 1
            return SimpleNamespace(st_dev=4, st_ino=inode)

        return SimpleNamespace(stat=stat)

    monkeypatch.setattr(pc, "Path", path)
    assert pc.process_mount_namespaces_match_without_user_namespaces(45, 42) is expected


@pytest.mark.parametrize("platform", ["win32", "darwin", "unsupported"])
def test_namespace_probe_is_unknown_on_other_platforms(monkeypatch, platform):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform=platform))
    assert pc.process_namespaces_match(45, 42) is None


@pytest.mark.parametrize("result,expected", [(0, False), (1, True), (-1, None), (2, None)])
def test_seatbelt_probe_queries_only_and_checks_its_result(monkeypatch, result, expected):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: "start")
    check = Mock(return_value=result)
    load = Mock(return_value=SimpleNamespace(sandbox_check=check))
    monkeypatch.setattr(pc.ctypes, "CDLL", load)
    assert pc.process_is_sandboxed(45) is expected
    load.assert_called_once_with("/usr/lib/libsandbox.dylib", use_errno=True)
    check.assert_called_once_with(45, None, 0)


@pytest.mark.parametrize("failure", ["unavailable", "recycled"])
def test_seatbelt_probe_unavailability_is_unknown(monkeypatch, failure):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="darwin"))
    starts = iter(["before", "after"])
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: next(starts))
    load = Mock(return_value=SimpleNamespace(sandbox_check=Mock(return_value=0)))
    if failure == "unavailable":
        load.side_effect = OSError
    monkeypatch.setattr(pc.ctypes, "CDLL", load)
    assert pc.process_is_sandboxed(45) is None


@pytest.mark.parametrize("platform", ["win32", "linux", "unsupported"])
def test_seatbelt_probe_is_unknown_on_other_platforms(monkeypatch, platform):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform=platform))
    assert pc.process_is_sandboxed(45) is None


@pytest.fixture
def seatbelt_read_probe(monkeypatch):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: "start")
    check = Mock(return_value=0)
    library = SimpleNamespace(sandbox_check=check)
    load = Mock(return_value=library)
    integer = Mock(in_dll=Mock(return_value=SimpleNamespace(value=0x100)))
    # Replace this module's ctypes binding, not the interpreter-wide ctypes
    # classes that other fixtures and real process helpers may be using.
    monkeypatch.setattr(
        pc, "ctypes", SimpleNamespace(CDLL=load, c_int=integer, c_char_p=ctypes.c_char_p)
    )
    return SimpleNamespace(check=check, library=library, load=load, integer=integer)


@pytest.mark.parametrize("result,expected", [(0, True), (1, False), (-1, None), (2, None)])
def test_seatbelt_read_probe_uses_path_filter_and_variadic_abi(
    tmp_path, seatbelt_read_probe, result, expected
):
    probe = seatbelt_read_probe
    probe.check.return_value = result
    target = tmp_path.resolve() / "memory.db"
    assert pc.process_can_read_under_sandbox(45, target) is expected
    probe.load.assert_called_once_with("/usr/lib/libsandbox.dylib", use_errno=True)
    probe.integer.in_dll.assert_called_once_with(probe.library, "SANDBOX_CHECK_NO_REPORT")
    assert probe.check.argtypes == [probe.integer, ctypes.c_char_p, probe.integer]
    assert probe.check.restype is probe.integer
    pid, operation, flags, path = probe.check.call_args.args
    assert (pid, operation, flags, path.value) == (
        45,
        b"file-read-data",
        0x101,
        os.fsencode(target),
    )
    assert not target.exists()


@pytest.mark.parametrize("failure", ["library", "symbol", "query", "recycled", "no_start"])
def test_seatbelt_read_probe_unknown_never_grants(
    tmp_path, monkeypatch, seatbelt_read_probe, failure
):
    probe = seatbelt_read_probe
    if failure == "library":
        probe.load.side_effect = OSError
    elif failure == "symbol":
        probe.integer.in_dll.side_effect = ValueError
    elif failure == "query":
        probe.check.side_effect = OSError
    else:
        starts = iter([None, None] if failure == "no_start" else ["before", "after"])
        monkeypatch.setattr(pc, "get_process_start_id", lambda pid: next(starts))
    assert pc.process_can_read_under_sandbox(45, tmp_path.resolve() / "memory.db") is None


@pytest.mark.parametrize("platform", ["linux", "win32", "unsupported"])
def test_seatbelt_read_probe_other_platforms_are_unknown(
    tmp_path, monkeypatch, seatbelt_read_probe, platform
):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform=platform))
    assert pc.process_can_read_under_sandbox(45, tmp_path.resolve() / "memory.db") is None
    seatbelt_read_probe.load.assert_not_called()


@pytest.mark.parametrize("pid", [True, 0, 1, -1, "45"])
def test_seatbelt_read_probe_rejects_invalid_pid(tmp_path, seatbelt_read_probe, pid):
    assert pc.process_can_read_under_sandbox(pid, tmp_path.resolve() / "memory.db") is None
    seatbelt_read_probe.load.assert_not_called()


def test_seatbelt_read_probe_requires_absolute_path(seatbelt_read_probe):
    assert pc.process_can_read_under_sandbox(45, Path("memory.db")) is None
    seatbelt_read_probe.load.assert_not_called()


def test_a_child_left_for_its_tree_job_joins_without_a_resume(monkeypatch):
    """Where a tree Job resumes the child, the agent job join comes first and resumes nothing."""
    from kiro_crew import cron_script_procs, windows_agent_job

    calls = []
    monkeypatch.setattr(windows_agent_job, "suspended_flag", lambda: 4)
    monkeypatch.setattr(windows_agent_job, "may_be_running", lambda pid: True)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: calls.append("join") or True)
    monkeypatch.setattr(pc, "resume_process_main_thread", lambda pid: calls.append("resume") or 1)
    asyncio.run(windows_agent_job.contain_async_child(_AsyncChild(calls), resume=False))
    cron_script_procs._contain_suspended_child(_AsyncChild(calls), resume=False)
    assert calls == ["join", "join"]


def test_the_script_cron_and_hook_join_the_agent_job_before_the_tree_job():
    """The tree Job resumes the child, so the agent job join must come before it."""
    from kiro_crew import cron_script
    from kiro_crew.hook_runtime import script_hooks

    for module, join in (
        (cron_script, "_contain_suspended_child(proc, resume=False)"),
        (script_hooks, "await windows_agent_job.contain_async_child("),
    ):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert source.index(join) < source.index("start_in_tree_job"), module.__name__


def test_a_script_cron_child_that_cannot_join_is_never_resumed(monkeypatch):
    """A failed join whose kill also fails must not reach the tree Job's resume."""
    from kiro_crew import cron_script_procs, windows_agent_job

    monkeypatch.setattr(windows_agent_job, "may_be_running", lambda pid: True)
    monkeypatch.setattr(windows_agent_job, "join", lambda pid: False)

    def kill():
        raise OSError("access denied")

    child = SimpleNamespace(pid=_AGENT, kill=kill)
    assert cron_script_procs._contain_suspended_child(child, resume=False) is False
    source = Path(cron_script_procs.__file__).with_name("cron_script.py").read_text("utf-8")
    assert "or _contain_suspended_child(proc, resume=False):" in source
