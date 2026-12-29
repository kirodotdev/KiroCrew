"""Tests for ``container.supervisor.process`` -- process-group launch and drain.

These use real OS processes (never a Kiro Crew gateway) so that killpg,
grandchild reaping and SIGKILL escalation are exercised for real.
"""

from __future__ import annotations

import os
import signal
import threading
import time

from container.supervisor.process import spawn_process_group

from .test_supervisor_fakes import (
    fake_argv,
    pid_alive,
    write_fake_backend,
)


def _wait_for(path, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


def _wait_for_pid(path, timeout=5.0):
    """Wait until ``path`` holds a parseable pid and return it as an int.

    A pidfile is created and then written in two syscalls, so it exists as a
    zero-byte file for an instant before the pid lands. Waiting on existence and
    parsing in a separate step lets the read observe that empty window and raise
    ``ValueError`` on ``int("")``. Folding the parse into the wait makes the
    window unreachable: the parse itself is the predicate.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            pid = int(path.read_text())
        except (FileNotFoundError, ValueError):
            pid = 0
        if pid > 0:
            return pid
        time.sleep(0.02)
    raise AssertionError(f"{path} never held a parseable pid within {timeout}s")


def test_wait_for_pid_survives_the_empty_pidfile_window(tmp_path):
    # Reproduce the two-syscall write a pidfile goes through: the file exists as
    # a zero-byte file first, and the pid lands a beat later. The wait must hold
    # for the content, not return on the bare existence and leave the caller to
    # parse an empty string.
    pidfile = tmp_path / "worker.pid"
    pidfile.write_text("")  # exists, empty -- the window the wait must not return in

    def _land_the_pid():
        time.sleep(0.1)
        pidfile.write_text("4242")

    writer = threading.Thread(target=_land_the_pid)
    writer.start()
    try:
        assert _wait_for_pid(pidfile) == 4242
    finally:
        writer.join()


def test_terminate_reaps_the_whole_group_including_a_grandchild(tmp_path):
    # A launcher plus a forked grandchild -- the two-process shape a real
    # kiro-cli worker has. Draining must take out both.
    script = write_fake_backend(tmp_path)
    parent_pidfile = tmp_path / "parent.pid"
    child_pidfile = tmp_path / "child.pid"
    pg = spawn_process_group(
        "backend",
        fake_argv(
            script,
            pidfile=parent_pidfile,
            child_pidfile=child_pidfile,
            spawn_child=True,
            ttl=30,
        ),
    )
    assert _wait_for(parent_pidfile)
    child_pid = _wait_for_pid(child_pidfile)

    pg.terminate(drain_timeout=5.0)

    assert pg.poll() is not None
    # The orphan that would survive a pid-only kill is gone.
    deadline = time.monotonic() + 3.0
    while pid_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not pid_alive(child_pid), "grandchild survived group teardown"


def test_terminate_drains_a_cooperative_child_without_sigkill(tmp_path):
    # The child exits cleanly on SIGTERM well within the drain window.
    script = write_fake_backend(tmp_path)
    pidfile = tmp_path / "p.pid"
    pg = spawn_process_group("backend", fake_argv(script, pidfile=pidfile, ttl=30))
    assert _wait_for(pidfile)

    t0 = time.monotonic()
    code = pg.terminate(drain_timeout=5.0)
    elapsed = time.monotonic() - t0

    assert code == 0, "cooperative child should exit 0 on SIGTERM"
    assert elapsed < 4.0, "should not have waited out the whole drain window"


def test_terminate_escalates_to_sigkill_when_sigterm_is_ignored(tmp_path):
    # A child that ignores SIGTERM must still be gone after the drain window.
    script = write_fake_backend(tmp_path)
    pidfile = tmp_path / "p.pid"
    pg = spawn_process_group(
        "backend", fake_argv(script, pidfile=pidfile, ignore_sigterm=True, ttl=30)
    )
    assert _wait_for(pidfile)

    code = pg.terminate(drain_timeout=0.5)

    assert pg.poll() is not None
    # SIGKILL shows up as a negative return code equal to -SIGKILL.
    assert code == -9, f"expected SIGKILL escalation, got {code}"


def test_terminate_is_idempotent_on_an_already_dead_group(tmp_path):
    script = write_fake_backend(tmp_path)
    pg = spawn_process_group("backend", fake_argv(script, ttl=0.2))
    # Let it exit on its own.
    deadline = time.monotonic() + 3.0
    while pg.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert pg.poll() is not None
    # A second teardown must not raise.
    pg.terminate(drain_timeout=1.0)


# --- Escaped-worker topology -----------------------------------------------
# A real kiro-cli worker spawns with start_new_session (acp.launch.launch), so it
# setsid's into its OWN process group and ESCAPES the backend's group. These two
# tests model that: killpg of the backend group cannot reach the worker, so the
# worker is reaped by the backend's own SIGTERM shutdown -- which is why the
# supervisor DRAINS the backend (SIGTERM, wait) before it ever SIGKILLs.


def test_drain_reaps_a_worker_that_escaped_into_its_own_session(tmp_path):
    # Backend spawns a setsid child (an "escaped worker") and, like the real
    # gateway, reaps it on SIGTERM. Draining must leave nothing behind.
    script = write_fake_backend(tmp_path)
    ppf, cpf = tmp_path / "b.pid", tmp_path / "w.pid"
    pg = spawn_process_group(
        "backend",
        fake_argv(
            script,
            pidfile=ppf,
            child_pidfile=cpf,
            spawn_child=True,
            child_setsid=True,
            reap_on_term=True,
            ttl=30,
        ),
    )
    assert _wait_for(ppf)
    worker = _wait_for_pid(cpf)
    # The worker really is in a different process group than the backend.
    assert os.getpgid(worker) != pg.pgid

    pg.terminate(drain_timeout=5.0)

    assert pg.poll() is not None
    deadline = time.monotonic() + 3.0
    while pid_alive(worker) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not pid_alive(worker), "backend's drain should have reaped the escaped worker"


def test_group_kill_alone_cannot_reach_an_escaped_worker(tmp_path):
    # Documents the limitation the drain exists to cover: if the backend never
    # reaps (here it ignores SIGTERM and is SIGKILLed), killpg of the backend's
    # group does NOT reach a worker that setsid'd out. The supervisor must rely
    # on the backend's graceful shutdown, not on the group kill, for workers.
    script = write_fake_backend(tmp_path)
    ppf, cpf = tmp_path / "b.pid", tmp_path / "w.pid"
    pg = spawn_process_group(
        "backend",
        fake_argv(
            script,
            pidfile=ppf,
            child_pidfile=cpf,
            spawn_child=True,
            child_setsid=True,
            ignore_sigterm=True,
            ttl=6,
        ),
    )
    assert _wait_for(ppf)
    worker = _wait_for_pid(cpf)
    try:
        pg.terminate(drain_timeout=0.5)  # SIGTERM ignored -> SIGKILL the backend group
        assert pg.poll() is not None
        # The escaped worker is in its own group, so the backend-group SIGKILL
        # never touched it.
        assert pid_alive(worker), "escaped worker unexpectedly died from group kill"
    finally:
        try:
            os.killpg(worker, signal.SIGKILL)  # its own group leader: pgid == pid
        except ProcessLookupError:
            pass


# ---------------------------------------------------------------------------
# A leader that exited on its own must still have its group swept.
#
# ``terminate`` has three return paths and two of them swept the group with SIGKILL. The
# one that did not was the first: the leader had already exited before ``terminate`` was
# called. That is the CRASH case, and it is where the sweep matters most, because the
# caller's next act is the sidecar's final backup cycle (``_teardown``) -- so a worker
# that survived is still writing while its own transcript is uploaded.
#
# The asymmetry was visible inside the function. The drain path carried the comment
# "Leader drained; sweep the group in case a grandchild lingers", which is the same state
# the early return was in, reaching the opposite conclusion.
# ---------------------------------------------------------------------------


def _crashed_leader_with_a_live_worker(tmp_path):
    """A leader that exits while the worker it forked keeps running."""
    script = write_fake_backend(tmp_path)
    child_pidfile = tmp_path / "worker.pid"
    group = spawn_process_group(
        "backend",
        fake_argv(
            script,
            run_dir=tmp_path,
            spawn_child=True,
            child_pidfile=child_pidfile,
            # The worker outlives any drain window used here; the leader leaves at once.
            ttl=120,
            leader_ttl=0,
        ),
        cwd=str(tmp_path),
    )
    worker_pid = _wait_for_pid(child_pidfile)

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and group.leader.poll() is None:
        time.sleep(0.02)
    assert group.leader.poll() is not None, "the leader should have exited on its own"
    assert pid_alive(worker_pid), "the worker should still be running"
    return group, worker_pid


def _await_gone(pid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.02)
    return False


def test_a_worker_left_by_a_crashed_leader_is_swept(tmp_path):
    """The escaped worker must be gone once terminate returns."""
    group, worker_pid = _crashed_leader_with_a_live_worker(tmp_path)
    try:
        code = group.terminate(0.5)
        assert code == 0, "the leader's own exit code must still be reported"
        assert _await_gone(worker_pid), "the worker survived a crashed leader's teardown"
    finally:
        try:
            os.kill(worker_pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass


def test_the_crash_test_drives_the_already_exited_path(tmp_path):
    """Non-vacuity: prove the test above exercises the EARLY RETURN, not the drain loop.

    Without this, a fixture whose leader was still alive would pass through the drain path,
    which always swept, and the early return would stay untested. A drain window far longer
    than the assertion tolerates is the discriminator: only the early return can beat it.
    """
    group, worker_pid = _crashed_leader_with_a_live_worker(tmp_path)
    try:
        assert group.poll() is not None, "poll() must already report an exit"
        started = time.monotonic()
        group.terminate(30.0)
        elapsed = time.monotonic() - started
        assert elapsed < 5.0, f"took {elapsed:.1f}s, so it waited on the drain loop"
    finally:
        try:
            os.kill(worker_pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass
