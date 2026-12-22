"""A memory cap on the gateway's own unit is reported apart and never gates agent work.

The figures are one dev host's: the pod gateway ran in
``kirocrew-pod@test-crew-wt.service`` (``MemoryMax=4G``, 2.32 GiB used, 0.26 GiB
of it file cache) while its agents ran in ``kirocrew.slice/kirocrew-agents.slice``
(185 GiB ``memory.high``, 144 GiB used, 83 GiB of it file cache), on a host with
170 GiB ``MemAvailable`` and PSI at zero. The gateway's walk counted its own 4 GiB
cap, so the posture read "~1.9 GB free, critical" and the memory guard stopped agent
trees that the cap does not hold, while ``resource_status`` in the agents' cgroup
read 122 GB. Each test fabricates that tree under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import sys
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest
from test_acp_launch_goldens import (
    _FakeHost,
    _launch_env,
    _launch_tools,
    _Recording,
    _request,
    _run_launch,
    _Scratch,
)

import kiro_crew.resource_status as rs
import kiro_crew.sandbox as sb
import kiro_crew.subagent as sa
from kiro_crew.dashboard import session_transfer
from kiro_crew.notifications import resource_pressure
from kiro_crew.notifications.bus import NotificationBus
from kiro_crew.notifications.resource_pressure import ResourcePressureNotifier
from kiro_crew.subagent_parts import host_memory

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="cgroup v2 walk is Linux-only")

GIB = 1024**3
HOST_AVAILABLE_KB = 177_853_588

POD_MAX = 4 * GIB
POD_CURRENT = 2_493_235_200
POD_FILE = (193_273_528, 85_899_345)  # active_file, inactive_file

SLICE_HIGH = 199_099_416_576
SLICE_MAX = 212_372_291_584
SLICE_CURRENT = 154_285_514_752
SLICE_FILE = (50_680_266_342, 38_225_208_934)  # active_file 47.2 GiB, inactive_file 35.6 GiB

#: This instance's own child of the shared slice, where a pod puts its agents' ceiling.
INSTANCE_SLICE = "kirocrew-agents-0123456789ab.slice"

POD_HEADROOM_GB = (POD_MAX - (POD_CURRENT - sum(POD_FILE))) / GIB
SLICE_HEADROOM_GB = (SLICE_HIGH - (SLICE_CURRENT - sum(SLICE_FILE))) / GIB


def _write_level(directory: Path, *, maximum: Any, current: int, high: Any = "max", files=(0, 0)):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "memory.max").write_text(f"{maximum}\n", encoding="ascii")
    (directory / "memory.high").write_text(f"{high}\n", encoding="ascii")
    (directory / "memory.current").write_text(f"{current}\n", encoding="ascii")
    (directory / "memory.stat").write_text(
        f"active_file {files[0]}\ninactive_file {files[1]}\nfile_dirty 0\nfile_writeback 0\n",
        encoding="ascii",
    )


@pytest.fixture
def host(tmp_path, monkeypatch):
    """The host's tree, with the walk started at the pod gateway's own cgroup."""
    manager = tmp_path / "user.slice" / "user-1.slice" / "user@1.service"
    pod = manager / "app.slice" / "app-kirocrew\\x2dpod.slice" / "kirocrew-pod@test-crew-wt.service"
    slice_dir = manager / "kirocrew.slice" / sb._CGROUP_AGENTS_SLICE
    for level in (tmp_path, tmp_path / "user.slice", manager.parent, manager):
        _write_level(level, maximum="max", current=SLICE_CURRENT + POD_CURRENT)
    _write_level(manager / "app.slice", maximum="max", current=POD_CURRENT)
    _write_level(pod.parent, maximum="max", current=POD_CURRENT)
    _write_level(pod, maximum=POD_MAX, current=POD_CURRENT, files=POD_FILE)
    _write_level(manager / "kirocrew.slice", maximum="max", current=SLICE_CURRENT)
    state = {"slice_current": SLICE_CURRENT, "slice_files": SLICE_FILE}

    def write_slice() -> None:
        _write_level(
            slice_dir,
            maximum=SLICE_MAX,
            high=SLICE_HIGH,
            current=state["slice_current"],
            files=state["slice_files"],
        )

    write_slice()
    state["write_slice"] = write_slice
    state["pod"] = pod
    state["slice_dir"] = slice_dir
    state["root"] = PurePosixPath(str(tmp_path))
    state["manager"] = manager
    state["instance"] = slice_dir / INSTANCE_SLICE
    monkeypatch.setattr(sa, "_agents_slice_name", lambda: INSTANCE_SLICE, raising=False)
    # This gateway wraps its spawns into the slice (systemd-run, a user manager).
    monkeypatch.setattr(sa, "_agent_spawns_wrapped", lambda: True, raising=False)
    root = PurePosixPath(str(tmp_path))
    monkeypatch.setattr(sa, "_cgroup_memory_roots", lambda: [(PurePosixPath(str(pod)), root, True)])
    template = str(tmp_path / "user.slice" / "user-{uid}.slice" / "user@{uid}.service")
    monkeypatch.setattr(sb, "_USER_MANAGER_CGROUP_BASE", template)
    monkeypatch.setattr(sa.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(sa.platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(sa.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(sa.platform_compat, "host_available_mib", lambda: HOST_AVAILABLE_KB // 1024)
    monkeypatch.setattr(sa.os, "getuid", lambda: 1)
    monkeypatch.setattr(sa.platform_compat, "effective_uid", lambda: 1)
    real_open = open

    def meminfo_open(path, *args, **kwargs):
        if path == "/proc/meminfo":
            return io.StringIO(f"MemAvailable: {HOST_AVAILABLE_KB} kB\n")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sa, "open", meminfo_open, raising=False)
    monkeypatch.setattr(rs, "_memory_limit_out_of_view", lambda: False)
    return state


def _probe() -> rs.ResourceStatus:
    return rs.probe(None)


def test_the_gateway_unit_cap_does_not_set_the_agent_figure(host):
    """Before: 1.9 GB, the pod unit's headroom. After: the agents slice's, ~124 GB."""
    assert sb._agents_slice_cgroup_dir() is not None
    assert sa._cgroup_available_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)
    assert sa._available_memory_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)
    status = _probe()
    assert status.available_gb == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)
    assert status.decision_posture == rs.POSTURE_AMPLE


def test_the_gateway_unit_cap_is_reported_apart(host):
    [(limit, headroom)] = sa.gateway_cgroup_levels()
    assert limit == POD_MAX
    assert headroom == pytest.approx(POD_HEADROOM_GB)
    status = _probe()
    assert status.gateway_cap is not None
    assert status.gateway_cap.limit_gb == pytest.approx(4.0)
    assert not status.gateway_cap_low  # 1.9 GB of 4 GB is not under min(4, 1)
    assert any(
        "Gateway process memory: ~1.9 GB left under its 4.0 GB" in line
        for line in status.summary_lines()
    )
    assert status.context_line() == ""


def test_import_admission_keeps_the_gateway_cap_and_the_gauge_does_not(host):
    own = session_transfer._cgroup_memory_bounds(measured_only=True)
    assert own[0] == POD_MAX
    assert session_transfer._cgroup_memory_bounds(measured_only=True, agents=True) == (None, None)


def _notifier(notes: list) -> ResourcePressureNotifier:
    return ResourcePressureNotifier(
        NotificationBus(sink=notes.append), sharing_hint_fn=lambda: None, psi_fn=lambda: 0.0
    )


def test_a_low_gateway_cap_alerts_but_stops_and_closes_nothing(host, monkeypatch):
    _write_level(host["pod"], maximum=POD_MAX, current=int(3.6 * GIB))
    status = _probe()
    assert status.gateway_cap_low
    assert status.decision_posture == rs.POSTURE_AMPLE
    assert "near its own memory limit" in status.context_line()
    monkeypatch.setattr(rs, "probe", lambda cfg=None: status)
    assert rs.admission_check().admitted
    notes: list = []
    notifier = _notifier(notes)
    assert notifier.guard_trigger(status) is None
    notifier.observe(status, 0.0)
    notifier.observe_gateway_cap(status)
    notifier.observe_gateway_cap(status)  # one note per low spell
    assert [n["title"] for n in notes] == ["Gateway process near its own memory limit"]


def test_a_real_anon_squeeze_in_the_agents_slice_still_trips_the_guard(host):
    """Page cache gone, the slice's working set within 1.5 GB of memory.high."""
    host["slice_current"] = SLICE_HIGH - int(1.5 * GIB)
    host["slice_files"] = (0, 0)
    host["write_slice"]()
    status = _probe()
    assert status.available_gb == pytest.approx(1.5)
    assert status.decision_posture == rs.POSTURE_CRITICAL
    assert _notifier([]).guard_trigger(status) == "critical"


def test_psi_on_a_tight_agent_figure_still_trips_the_guard(host):
    host["slice_current"] = SLICE_HIGH - 3 * GIB
    host["slice_files"] = (0, 0)
    host["write_slice"]()
    status = _probe()
    assert status.decision_posture == rs.POSTURE_TIGHT
    notifier = _notifier([])
    notifier._psi = resource_pressure.GUARD_PSI_FULL_AVG10
    assert notifier.guard_trigger(status) == "psi"


def test_a_process_inside_the_agents_slice_counts_its_own_scope_as_agent_memory(host, monkeypatch):
    """A tool server answering resource_status sits in an agent scope under the slice."""
    instance = host["instance"]
    scope = instance / "kirocrew-rt-0.scope"
    _write_level(instance, maximum="max", current=GIB)
    _write_level(scope, maximum=2 * GIB, current=int(1.5 * GIB))
    monkeypatch.setattr(
        sa, "_cgroup_memory_roots", lambda: [(PurePosixPath(str(scope)), host["root"], True)]
    )
    assert sa._container_cgroup_available_gb() == pytest.approx(0.5)
    assert sa.gateway_cgroup_levels() == []
    assert _probe().gateway_cap is None


def test_a_tool_server_the_sandbox_keeps_from_wrapping_names_its_pod_ceiling(host, monkeypatch):
    """The user manager is masked, yet the pod's child slice it runs in still binds."""
    instance = host["instance"]
    scope = instance / "kirocrew-rt-0.scope"
    _write_level(instance, maximum=8 * GIB, current=int(7.5 * GIB))
    _write_level(scope, maximum=4 * GIB, current=2 * GIB)
    monkeypatch.setattr(sa, "_agent_spawns_wrapped", lambda: False)
    monkeypatch.setattr(
        sa, "_cgroup_memory_roots", lambda: [(PurePosixPath(str(scope)), host["root"], True)]
    )
    level, headroom = sa._agents_slice_binding()
    assert level == instance
    assert headroom == pytest.approx(0.5)
    status = _probe()
    assert status.agent_ceiling is not None
    assert status.agent_ceiling.ceiling_gb == pytest.approx(8.0)
    assert "under the 8.0 GB agent memory ceiling" in status.memory_reading()
    # The ancestry walk passes the child too; the attribution leaves that level out.
    assert sa._container_cgroup_available_gb(measured_only=True) == pytest.approx(0.5)
    excluded = sa._container_cgroup_available_gb(measured_only=True, excluding=instance)
    assert excluded == pytest.approx(2.0)


def test_this_instance_child_slice_ceiling_binds_agent_memory(host):
    """A pod puts its agents' MemoryMax on its own child of the shared slice."""
    _write_level(host["instance"], maximum=8 * GIB, current=int(6.5 * GIB))
    assert sa._agents_slice_available_gb() == pytest.approx(1.5)
    status = _probe()
    assert status.decision_posture == rs.POSTURE_CRITICAL
    # The advisory names the child's 8 GiB ceiling, the one that bound.
    assert status.agent_ceiling is not None
    assert status.agent_ceiling.ceiling_gb == pytest.approx(8.0)
    assert "under the 8.0 GB agent memory ceiling" in status.memory_reading()


def test_a_cap_on_the_slice_parent_binds_agent_memory(host):
    """MemoryMax on kirocrew.slice, 1 GiB left, while the slice itself is roomy."""
    parent = host["slice_dir"].parent
    _write_level(
        parent,
        maximum=SLICE_CURRENT - sum(SLICE_FILE) + GIB,
        current=SLICE_CURRENT,
        files=SLICE_FILE,
    )
    assert sa._agents_slice_available_gb() == pytest.approx(1.0)
    assert _probe().decision_posture == rs.POSTURE_CRITICAL


def test_a_cap_on_the_slice_parent_binds_before_the_slice_exists(host):
    """At boot no scope holds the slice up, and kirocrew.slice's 0.5 GiB left still binds."""
    import shutil

    shutil.rmtree(host["slice_dir"])
    assert sb._agents_slice_cgroup_dir() is None
    _write_level(
        host["slice_dir"].parent,
        maximum=SLICE_CURRENT - sum(SLICE_FILE) + GIB // 2,
        current=SLICE_CURRENT,
        files=SLICE_FILE,
    )
    assert sa._agents_slice_available_gb() == pytest.approx(0.5)
    assert _probe().decision_posture == rs.POSTURE_CRITICAL


def test_unwrapped_spawns_read_the_shared_slice_alone(host, monkeypatch):
    """An unwrapped spawn enters neither the child nor kirocrew.slice."""
    _write_level(host["instance"], maximum=8 * GIB, current=int(6.5 * GIB))
    monkeypatch.setattr(sa, "_agent_spawns_wrapped", lambda: False)
    assert sa._agents_slice_available_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)


def test_each_gateway_level_is_judged_against_its_own_limit(host):
    """A 32 GiB parent with 1.5 GiB left is low even when its 4 GiB child is not."""
    _write_level(host["pod"], maximum=POD_MAX, current=GIB)
    _write_level(host["pod"].parent, maximum=32 * GIB, current=int(30.5 * GIB))
    status = _probe()
    assert status.gateway_cap is not None
    assert status.gateway_cap.limit_gb == pytest.approx(32.0)
    assert status.gateway_cap.headroom_gb == pytest.approx(1.5)
    assert status.gateway_cap_low


def test_a_remote_turn_still_carries_the_gateway_cap_sentence(host):
    _write_level(host["pod"], maximum=POD_MAX, current=int(3.6 * GIB))
    line = _probe().context_line(remote=True)
    assert line.startswith("[RESOURCES]")
    assert "near its own memory limit" in line


def test_unwrapped_spawns_keep_the_gateway_cap_as_agent_memory(host, monkeypatch):
    """No scope wrapping: a spawn inherits the pod unit's cgroup, whatever slice exists."""
    monkeypatch.setattr(sa, "_agent_spawns_wrapped", lambda: False)
    assert sa._container_cgroup_available_gb() == pytest.approx(POD_HEADROOM_GB)
    assert sa.gateway_cgroup_levels() == []
    assert _probe().gateway_cap is None


def test_work_inside_the_gateway_still_reads_its_own_cap(host):
    """An in-process model, a recall child, a semantic set: the pod cap bounds them."""
    assert sa._available_memory_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)
    assert sa._gateway_available_memory_gb() == pytest.approx(POD_HEADROOM_GB, abs=0.01)


def test_work_inside_the_gateway_is_not_bounded_by_the_agents_slice(host):
    """The gateway is not charged to the agents slice, so a full one leaves its figure."""
    host["slice_current"] = SLICE_HIGH - GIB
    host["slice_files"] = (0, 0)
    host["write_slice"]()
    _write_level(host["instance"], maximum=8 * GIB, current=int(7.5 * GIB))
    assert sa._available_memory_gb() == pytest.approx(0.5)
    assert sa._gateway_available_memory_gb() == pytest.approx(POD_HEADROOM_GB, abs=0.01)


def test_wrapped_spawns_place_the_slice_before_its_directory_exists(host):
    """At boot or idle no scope holds the slice up, and the pod cap still is not agent memory."""
    import shutil

    shutil.rmtree(host["slice_dir"])
    assert sb._agents_slice_cgroup_dir() is None
    expected_gb = HOST_AVAILABLE_KB / 1024 / 1024
    assert sa._available_memory_gb() == pytest.approx(expected_gb, abs=0.01)
    [(limit, _headroom)] = sa.gateway_cgroup_levels()
    assert limit == POD_MAX


#: A pid no real process holds: the start ids below come from a stand-in process table.
AGENT_PID = 99_999_999_999


def _process_table(monkeypatch) -> dict[int, str]:
    """pid -> start id of the processes that run; a test removes or replaces an entry."""
    running: dict[int, str] = {}
    monkeypatch.setattr(sa.platform_compat, "get_process_start_id", running.get)
    return running


def test_an_agent_launched_unscoped_keeps_the_pod_cap_in_the_agent_figure_until_it_exits(
    host, monkeypatch, tmp_path
):
    """Scopes were away at its launch, so the agent runs under the pod unit's cap.

    The fixture's wrap check says scopes are back. While that agent runs, the pod cap
    stays in the agent figure and is not reported apart; once it exits, it leaves.
    """
    _launch_env(monkeypatch)
    running = _process_table(monkeypatch)
    running[AGENT_PID] = "start-1"

    async def _spawn(*_argv, **_kwargs):
        return SimpleNamespace(pid=AGENT_PID)

    tools = dataclasses.replace(
        _launch_tools(_Recording(), scratch=_Scratch(None), scoped=False),
        create_subprocess_limited=_spawn,
    )
    _run_launch(_FakeHost(tmp_path), _request(), tools)
    assert sa._available_memory_gb() == pytest.approx(POD_HEADROOM_GB, abs=0.01)
    assert sa.gateway_cgroup_levels() == []
    assert _probe().gateway_cap is None
    del running[AGENT_PID]
    assert sa._available_memory_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)
    [(limit, _headroom)] = sa.gateway_cgroup_levels()
    assert limit == POD_MAX


def test_a_reused_pid_does_not_keep_the_pod_cap(host, monkeypatch, tmp_path):
    """Another process that took the exited agent's pid is not that agent."""
    _launch_env(monkeypatch)
    running = _process_table(monkeypatch)
    running[AGENT_PID] = "start-1"

    async def _spawn(*_argv, **_kwargs):
        return SimpleNamespace(pid=AGENT_PID)

    tools = dataclasses.replace(
        _launch_tools(_Recording(), scratch=_Scratch(None), scoped=False),
        create_subprocess_limited=_spawn,
    )
    _run_launch(_FakeHost(tmp_path), _request(), tools)
    assert sa._available_memory_gb() == pytest.approx(POD_HEADROOM_GB, abs=0.01)
    running[AGENT_PID] = "start-2"
    assert sa._available_memory_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)


def test_a_knowledge_worker_started_unscoped_keeps_the_pod_cap_until_it_stops(host, monkeypatch):
    """The knowledge pool starts its CLI worker itself, not through the ACP launch.

    Started with scopes away, that agent pins the pod cap in the figure as a launched one
    does, until the worker stops it.
    """
    from kiro_crew.knowledge import llm_pool

    running = _process_table(monkeypatch)
    running[AGENT_PID] = "start-1"

    class _Quiet:
        async def readline(self) -> bytes:
            await asyncio.get_running_loop().create_future()  # nothing arrives; the stop cancels
            return b""

    async def _sandboxed(cmd, **_kwargs):
        return cmd, None

    async def _spawn(*_argv, **_kwargs):
        return SimpleNamespace(pid=AGENT_PID, returncode=None, stdout=_Quiet())

    async def _reap(proc, **_kwargs):
        proc.returncode = -9
        del running[proc.pid]

    monkeypatch.setattr(llm_pool, "wrap_argv_async", _sandboxed)
    monkeypatch.setattr(llm_pool, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(llm_pool, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(llm_pool.platform_compat, "kill_and_reap", _reap)
    worker = llm_pool.CCWorker(sandbox_mode="off")
    worker._claude_bin = "claude"

    async def _scenario():
        try:
            await worker._spawn_process()
            assert sa._available_memory_gb() == pytest.approx(POD_HEADROOM_GB, abs=0.01)
        finally:
            await worker.shutdown()
        assert sa._available_memory_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)

    asyncio.run(_scenario())


def test_a_tool_child_spawned_unscoped_never_pins_the_pod_cap(host, monkeypatch):
    """A file search with scopes away is not an agent: nothing records it, so it pins nothing."""
    running = _process_table(monkeypatch)
    monkeypatch.setattr(sb, "_CGROUP_WARNED", True)  # the one-time warning is spent
    monkeypatch.setattr(sb, "_probe_cgroup_scope", lambda: (False, "user bus unreachable"))
    argv = ["grep", "-r", "needle", "."]
    assert sb.cgroup_scope_argv(argv) == argv
    running[AGENT_PID] = "start-1"  # the tool child still runs
    # The fixture stands the wrap check in; the real one reads the facade's globals.
    real_wrap_check = host_memory._agent_spawns_wrapped
    monkeypatch.setattr(sa, "_agent_spawns_wrapped", real_wrap_check)
    monkeypatch.setattr(sa, "_probe_cgroup_scope", lambda: (True, "ok"))
    monkeypatch.setattr(sa.platform_compat, "trusted_system_bin_quiet", lambda name: "/x/" + name)
    assert real_wrap_check() is True
    assert sa._available_memory_gb() == pytest.approx(SLICE_HEADROOM_GB, abs=0.01)
