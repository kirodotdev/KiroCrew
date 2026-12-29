"""Windows supervision: immutable containment, restart visibility and safe refusal."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import types

import pytest
from test_pod_windows_run import contained
from test_pod_windows_run import model as model
from test_pod_windows_stop_race import _held

from kiro_crew import platform_compat as pc
from kiro_crew.pod import _windows_run as runs
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import windows as win
from kiro_crew.pod.config import EXIT_REFUSED_UNRECOVERABLE, POD_HEALTH_WAIT_SECS_DEFAULT
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import unallocatable_pids

__all__ = ["model", "supervisor"]

# The run record refuses a pid wider than 32 bits, and unallocatable_pids()
# values stay unallocatable when truncated to 32 bits. Ascending, because the
# supervisor fixture counts a live pid above a gateway's as that gateway's child.
_GATEWAY_PID, _SUCCESSOR_A_PID, _SUCCESSOR_B_PID, _SUCCESSOR_C_PID = sorted(
    pid & 0xFFFFFFFF for pid in unallocatable_pids(4)
)


def test_the_mutex_locks_through_the_shared_cross_platform_helper(model, monkeypatch):
    cfg, _state = model
    seen = {}
    real_open, real_lock = rt.open_lock_file, rt.file_lock

    def opening(path):
        seen["path"] = str(path)
        return real_open(path)

    def locking(fd, **kwargs):
        seen.update(fd=fd, exclusive=kwargs.get("exclusive"))
        return real_lock(fd, **kwargs)

    monkeypatch.setattr(rt, "open_lock_file", opening)
    monkeypatch.setattr(rt, "file_lock", locking)
    with rt.pod_name_mutex(cfg, "demo"):
        pass
    assert seen["path"] == str(cfg.pods_dir / f"{cfg.unit_prefix}@demo.lock")
    assert isinstance(seen["fd"], int) and seen["exclusive"] is True


def test_two_contenders_on_one_name_serialize(model):
    cfg, _state = model
    entered = threading.Event()
    release = threading.Event()
    second = threading.Event()
    events = []

    def first():
        with rt.pod_name_mutex(cfg, "demo"):
            events.append("first")
            entered.set()
            assert release.wait(5)
            events.append("first_exit")

    def other():
        assert entered.wait(5)
        with rt.pod_name_mutex(cfg, "demo"):
            events.append("second")
            second.set()

    threads = [threading.Thread(target=first), threading.Thread(target=other)]
    try:
        for thread in threads:
            thread.start()
        assert entered.wait(5)
        assert not second.is_set()
    finally:
        release.set()
        for thread in threads:
            thread.join(5)
    assert not any(thread.is_alive() for thread in threads)
    assert events == ["first", "first_exit", "second"]


def test_the_mutex_stays_reentrant_within_one_thread(model):
    cfg, _state = model
    key = f"{cfg.unit_prefix}@demo"
    with rt.pod_name_mutex(cfg, "demo"):
        with rt.pod_name_mutex(cfg, "demo"):
            assert rt._MUTEX_STATE.held[key] == 2
        assert rt._MUTEX_STATE.held[key] == 1
    assert rt._MUTEX_STATE.held[key] == 0


def test_a_stuck_holder_refuses_rather_than_running_unserialized(model, monkeypatch):
    cfg, _state = model
    monkeypatch.setattr(pc, "IS_POSIX", False)
    monkeypatch.setattr(pc, "_win_acquire_blocking", lambda fd, timeout=None: False)
    with pytest.raises(OSError, match="refusing to proceed unserialized"):
        with rt.pod_name_mutex(cfg, "demo"):
            pytest.fail("must not enter without the lock")


@pytest.fixture
def supervisor(model, monkeypatch, tmp_path):
    cfg, state = model
    monkeypatch.setattr(win, "CREATE_SUSPENDED", 0x4)
    monkeypatch.setattr(win, "CREATE_NEW_PROCESS_GROUP", 0x200)
    runs.reserve(cfg, "demo")
    runs.claim(cfg, "demo")  # The boot claims before provisioning; the supervisor checks it.
    alive = {_GATEWAY_PID}
    tokens = {
        _GATEWAY_PID: "100",
        _SUCCESSOR_A_PID: "200",
        _SUCCESSOR_B_PID: "300",
        _SUCCESSOR_C_PID: "400",
    }
    state.alive, state.tokens, state.recorded = alive, tokens, []
    state.sidecar, state.stale_reads = None, 0
    state.argv, state.env, state.exit_code = ["gateway"], {}, 0
    state.binary = tmp_path / "kirocrew"

    class Proc:
        pid = _GATEWAY_PID
        _handle = 8001

        def poll(self):
            return None if self.pid in alive else 0

        def kill(self):
            state.events.append("kill_original")
            alive.discard(self.pid)

        def wait(self, timeout=None):
            alive.discard(self.pid)
            return state.exit_code

    def spawn(*args, **kwargs):
        state.spawn_args, state.spawn_kwargs = args, kwargs
        state.events.append("spawn")
        assert kwargs["creationflags"] & win.CREATE_SUSPENDED
        assert runs.read(cfg, "demo")["state"] == "preparing"
        return Proc()

    monkeypatch.setattr(win.subprocess, "Popen", spawn)
    monkeypatch.setattr(
        win.jobs.pc, "_windows_process_handle_identity", lambda _h: (_GATEWAY_PID, 100, None)
    )
    monkeypatch.setattr(win, "process_start_time", tokens.get)
    monkeypatch.setattr(win, "pid_exists", lambda pid: pid in alive)
    monkeypatch.setattr(win, "apply_windows_resource_ceiling", lambda _pid: False)
    monkeypatch.setattr(win.jobs, "open_identity", lambda pid, token: pid + 10000)
    monkeypatch.setattr(win, "resume_process_main_thread", lambda _pid: True)
    real_record = win.record_supervised_pid

    def record(config, name, pid):
        state.recorded.append(pid)
        real_record(config, name, pid)

    monkeypatch.setattr(win, "record_supervised_pid", record)

    def sidecar(_path):
        if state.stale_reads:
            state.stale_reads -= 1
            return None
        return state.sidecar

    monkeypatch.setattr(win.run_marker, "read_pid_record_path", sidecar)
    monkeypatch.setattr(win.run_marker, "pid_start_token", tokens.get)
    monkeypatch.setattr(
        win, "_live_children_of", lambda pid, _token: [child for child in alive if child > pid]
    )

    def run():
        return win.supervise_gateway(
            cfg,
            "demo",
            state.binary,
            state.argv,
            state.env,
            gateway_pid_record=tmp_path / "gateway.pid",
        )

    return cfg, state, run


@pytest.mark.parametrize("count", [1, 2, 3])
def test_each_restart_is_adopted_with_advanced_anchor_and_unchanged_generation(
    supervisor, monkeypatch, count
):
    cfg, state, run = supervisor
    generation = runs.read(cfg, "demo")["generation"]
    sequence = [_SUCCESSOR_A_PID, _SUCCESSOR_B_PID, _SUCCESSOR_C_PID][:count]
    state.alive.add(sequence[0])
    state.sidecar = (sequence[0], state.tokens[sequence[0]])

    def wait(pid, token, *, on_poll=None):
        assert win._read_pid_record(cfg, "demo") == (pid, token)
        assert runs.read(cfg, "demo")["generation"] == generation
        on_poll()
        state.alive.discard(pid)
        index = sequence.index(pid) + 1
        if index < len(sequence):
            successor = sequence[index]
            state.alive.add(successor)
            state.sidecar = (successor, state.tokens[successor])
            state.stale_reads = 1

    monkeypatch.setattr(win, "_wait_for_pid", wait)
    assert run() == 0
    assert state.recorded == [_GATEWAY_PID, *sequence]
    assert runs.read(cfg, "demo")["state"] == "drained"
    assert state.events.count("close_identity") == count


@pytest.mark.parametrize(
    "failure",
    [
        "initial_record",
        "partial_record",
        "successor_record",
        "successor_identity",
        "marker",
        "foreign_successor",
    ],
)
def test_untrackable_boot_or_successor_never_serves_outside_retained_containment(
    supervisor, monkeypatch, failure
):
    cfg, state, run = supervisor
    state.alive.add(_SUCCESSOR_A_PID)
    state.sidecar = (_SUCCESSOR_A_PID, "200")
    if failure in {"initial_record", "partial_record", "successor_record"}:
        original = win.record_supervised_pid

        def write(config, name, pid):
            if pid == (_SUCCESSOR_A_PID if failure == "successor_record" else _GATEWAY_PID):
                if failure == "partial_record":
                    win.pid_record_path(config, name).write_text(
                        f"{_GATEWAY_PID}\n", encoding="utf-8"
                    )
                raise OSError("pid record unavailable")
            original(config, name, pid)

        monkeypatch.setattr(win, "record_supervised_pid", write)
    elif failure == "successor_identity":
        state.tokens.pop(_SUCCESSOR_A_PID)
        monkeypatch.setattr(win, "_await_successor", lambda *_a: _SUCCESSOR_A_PID)
    elif failure == "marker":
        monkeypatch.setattr(win, "_begin_handoff", lambda *_a: False)
    else:
        monkeypatch.setattr(win.jobs.PodJob, "contains", lambda *_a: False)
    result = run()
    assert result == (0 if failure == "marker" else EXIT_REFUSED_UNRECOVERABLE)
    assert state.active == 0
    assert "job_zero" in state.events
    assert not win.pid_record_path(cfg, "demo").exists()
    assert not win.handoff_marker_path(cfg, "demo").exists()
    expected = "preparing" if failure in {"initial_record", "partial_record"} else "drained"
    assert runs.read(cfg, "demo")["state"] == expected


def test_ordinary_child_is_not_adopted_and_adoption_timeout_still_drains_job(
    supervisor, monkeypatch, capsys
):
    cfg, state, run = supervisor
    state.alive.add(_SUCCESSOR_A_PID)
    monkeypatch.setattr(win, "SUCCESSOR_ADOPT_TIMEOUT_SECS", 0)
    assert run() == 0
    assert state.recorded == [_GATEWAY_PID]
    assert state.active == 0
    assert runs.read(cfg, "demo")["state"] == "drained"
    assert (
        f"no restart successor claimed the pod within 0s of gateway pid {_GATEWAY_PID}"
        in capsys.readouterr().out
    )


def test_a_successor_that_claims_late_in_a_full_boot_is_still_adopted(supervisor, monkeypatch):
    """The successor writes its sidecar only once its listener is bound, at the end
    of a whole boot. One that needs longer than a short fixed window but less than
    the budget a first boot gets is a restart, and draining it takes the pod down."""
    cfg, state, run = supervisor
    state.alive.add(_SUCCESSOR_A_PID)
    now = [0.0]
    claim_at = POD_HEALTH_WAIT_SECS_DEFAULT - 5.0

    def sleep(secs):
        now[0] += secs
        if now[0] >= claim_at:
            state.sidecar = (_SUCCESSOR_A_PID, state.tokens[_SUCCESSOR_A_PID])

    monkeypatch.setattr(
        win, "time", types.SimpleNamespace(monotonic=lambda: now[0], sleep=sleep, time=time.time)
    )

    def wait(pid, _token, *, on_poll=None):
        state.alive.discard(pid)

    monkeypatch.setattr(win, "_wait_for_pid", wait)
    assert run() == 0
    assert state.recorded == [_GATEWAY_PID, _SUCCESSOR_A_PID]
    assert runs.read(cfg, "demo")["state"] == "drained"


def test_launcher_anchor_uses_dead_gateway_sidecar(supervisor, monkeypatch):
    _cfg, state, run = supervisor
    state.sidecar = (_SUCCESSOR_A_PID, "200")
    anchors = []
    monkeypatch.setattr(
        win, "_await_successor", lambda _path, pid, token: anchors.append((pid, token))
    )
    assert run() == 0
    assert anchors == [(_SUCCESSOR_A_PID, "200")]


@pytest.mark.parametrize("hold", ["none", "undeletable", "open_handle"])
def test_a_restarting_pod_reads_as_running_until_its_supervisor_stops_waiting(
    supervisor, monkeypatch, hold
):
    """Until the successor is adopted the pid record names the gateway that exited.

    The pod is restarting, not stopped, for that whole wait. Once the supervisor stops
    waiting it drains its Job, and from then on the same readers read it as stopped,
    also while another program holds the marker so that it cannot be deleted. On
    Windows an ordinary open shares no delete access, as a scanner's open can.
    """
    cfg, state, run = supervisor
    # The supervisor is this process: the run record names it as the publisher.
    state.alive.add(os.getpid())
    state.tokens[os.getpid()] = runs.read(cfg, "demo")["publisher"][1]
    marker = win.handoff_marker_path(cfg, "demo")
    if hold == "undeletable":
        _held(monkeypatch, marker, holds=sys.maxsize)
    handles = []
    seen = []

    def read(phase):
        readers = (win.is_active(cfg, "demo"), win.unit_state(cfg, "demo"), win.active_names(cfg))
        seen.append((phase, *readers))

    def awaiting(_record, _reaped_pid, _reaped_token):
        assert win.supervised_pid(cfg, "demo") is None
        if hold == "open_handle":
            handles.append(marker.open("rb"))
        read("awaiting")
        return None

    drain = win.jobs.PodJob.terminate_and_wait

    def draining(job, *, timeout):
        read("draining")
        return drain(job, timeout=timeout)

    monkeypatch.setattr(win, "_await_successor", awaiting)
    monkeypatch.setattr(win.jobs.PodJob, "terminate_and_wait", draining)
    try:
        assert run() == 0
        read("drained")
    finally:
        for handle in handles:
            handle.close()
    assert seen == [
        ("awaiting", True, ("active", 0), {"demo"}),
        ("draining", False, ("inactive", 0), set()),
        ("drained", False, ("inactive", 0), set()),
    ]


@pytest.mark.parametrize(
    "case", ["late_in_the_window", "mid_rewrite", "expired", "supervisor_gone"]
)
def test_a_handoff_counts_only_while_its_marker_is_fresh_and_its_supervisor_lives(
    model, monkeypatch, case
):
    """A marker counts for the whole adopt window, a full successor boot, and also
    while a rewrite has emptied it. One left by a supervisor that died, or one older
    than the window, names a stopped pod."""
    cfg, _state = model
    contained(cfg)  # A `ready` run whose supervisor is pid 777.
    win.record_supervised_pid(cfg, "demo", _GATEWAY_PID)  # The gateway that exited.
    marker = win.handoff_marker_path(cfg, "demo")
    marker.write_text("" if case == "mid_rewrite" else "777\n100\n", encoding="utf-8")
    clock = ManualClock()
    clock.install(monkeypatch, win)
    bound = win.SUCCESSOR_ADOPT_TIMEOUT_SECS + win._HANDOFF_FRESHNESS_MARGIN_SECS
    age = bound if case == "expired" else bound - 1
    stamp = clock.time_ns() - int(age) * 1_000_000_000
    os.utime(marker, ns=(stamp, stamp))
    monkeypatch.setattr(win, "pid_exists", lambda pid: pid == 777 and case != "supervisor_gone")
    running = case in ("late_in_the_window", "mid_rewrite")
    assert win.is_active(cfg, "demo") is running
    assert win.unit_state(cfg, "demo") == (("active", 0) if running else ("inactive", 0))
    assert win.active_names(cfg) == ({"demo"} if running else set())


def test_up_takes_a_restarting_pod_as_running_instead_of_refusing(
    model, monkeypatch, tmp_path, capsys
):
    """Read as stopped, a pod mid-restart has a pid record naming no live gateway,
    and `up` refused it."""
    cfg, _state = model
    contained(cfg)
    win.record_supervised_pid(cfg, "demo", _GATEWAY_PID)
    win.handoff_marker_path(cfg, "demo").write_text("777\n100\n", encoding="utf-8")
    monkeypatch.setattr(win, "pid_exists", lambda pid: pid == 777)
    monkeypatch.setattr(pod_cli, "_resolve_or_die", lambda *_a: tmp_path / "checkout")
    monkeypatch.setattr(pod_cli, "_audit", lambda *_a, **_kw: None)
    monkeypatch.setattr(pod_cli.prov, "has_venv", lambda *_a: True)
    monkeypatch.setattr(pod_cli.prov, "has_dist", lambda *_a: True)
    monkeypatch.setattr(rt, "derive_port", lambda *_a: 8611)
    monkeypatch.setattr(rt, "start_pod", lambda *_a: pytest.fail("a running pod was started"))
    monkeypatch.setattr(pod_cli, "_wait_healthy", lambda *_a, **_kw: 200)
    monkeypatch.setattr(rt, "mint_token", lambda *_a: "test-token")
    args = argparse.Namespace(
        name="demo",
        seed=None,
        ttl="2h",  # flake-ok: ttl is the token lifetime `up` records, not a wait or deadline
        json=True,
        provision=False,
    )
    pod_cli._up(cfg, args)
    assert json.loads(capsys.readouterr().out)["token"] == "test-token"


@pytest.mark.parametrize("state_name", ["reserved", "preparing_live"])
def test_interrupted_boot_publication_preserves_evidence_and_rejects_retry(
    model, monkeypatch, state_name
):
    """An unclaimed reservation and a live provisioner are both preserved.

    `reserved` names no producer, so nothing can be proven gone. `preparing` with a
    publisher whose process object is still live is a boot in progress; it is
    waited for, never terminated, and refused when the wait runs out.
    """
    cfg, state = model
    runs.reserve(cfg, "demo")
    if state_name == "preparing_live":
        record = runs.claim(cfg, "demo")
        record["publisher"] = [777, "100"]  # A different, live producer.
        runs.publish(cfg, "demo", record)
        monkeypatch.setattr(win.jobs, "open_identity", lambda *_a: 8100)
        monkeypatch.setattr(win.jobs, "wait_identity", lambda *_a, **_kw: False)
    else:
        monkeypatch.setattr(win.jobs, "open_identity", lambda *_a: None)
    before = runs.path(cfg, "demo").read_bytes()
    assert win.stop(cfg, "demo", timeout=0).returncode == 1
    assert win.start(cfg, "demo").returncode == 1
    assert runs.path(cfg, "demo").read_bytes() == before
    assert not {"create_job", "retire", "/End", "/Delete"}.intersection(state.events)


def test_claim_and_publication_failures_never_spawn_an_unreserved_gateway(
    model, monkeypatch, tmp_path
):
    cfg, _state = model
    runs.reserve(cfg, "demo")
    monkeypatch.setattr(
        win.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("no claimed publisher")
    )
    # The supervisor never claims for itself: a reservation nobody claimed refuses.
    with pytest.raises(OSError, match="own claimed run"):
        win.supervise_gateway(
            cfg, "demo", tmp_path / "gateway", [], {}, gateway_pid_record=tmp_path / "gw.pid"
        )
    monkeypatch.setattr(
        runs, "publish", lambda *_a: (_ for _ in ()).throw(OSError("publish failed"))
    )
    with pytest.raises(OSError, match="publish failed"):
        runs.claim(cfg, "demo")
    assert runs.read(cfg, "demo")["state"] == "reserved"


def test_pid_record_probes_keep_identity_separate_from_liveness(model, monkeypatch):
    cfg, _state = model
    win.record_supervised_pid(cfg, "demo", _GATEWAY_PID)
    monkeypatch.setattr(win, "pid_exists", lambda _pid: False)
    assert win.supervised_pid(cfg, "demo") is None
    monkeypatch.setattr(win, "pid_exists", lambda _pid: True)
    assert win.supervised_pid(cfg, "demo") == _GATEWAY_PID
    monkeypatch.setattr(win, "process_start_time", lambda _pid: "200")
    assert win.supervised_pid(cfg, "demo") is None


@pytest.mark.parametrize("failure", ["wrapper", "delete"])
def test_unload_failure_preserves_home_and_durable_receipt(model, monkeypatch, failure):
    cfg, state = model
    contained(cfg)
    wrapper = win.write_task_script(cfg, "demo")
    if failure == "wrapper":
        real_unlink = type(wrapper).unlink

        def unlink(path, *args, **kwargs):
            if path == wrapper:
                raise OSError("wrapper refused")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(type(wrapper), "unlink", unlink)
    else:
        monkeypatch.setattr(
            win,
            "schtasks",
            lambda *args: subprocess.CompletedProcess([], int(args[0] == "/Delete"), "", ""),
        )
    monkeypatch.setattr(rt, "cleanup_home", lambda *_a: pytest.fail("failed unload must keep HOME"))
    assert rt.stop_pod(cfg, "demo").returncode == 1
    assert wrapper.exists()
    assert runs.read(cfg, "demo")["state"] == "drained"
