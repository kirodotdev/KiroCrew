"""A model server that exits is not reported ``running`` while its log is read.

``is_local_preset`` lets the decisions send path use the local port only while
the runtime reports ``running``. After the server exits its port is free, and
another process can bind it. The runtime leaves ``running`` as soon as
``proc.wait()`` returns, before it reads ``server.log`` (in full) for the
status's error text, so the freed port is not attested during that read. The
failure count, the backoff and the error text with the log tail follow as before.
"""

from __future__ import annotations

import pytest
from test_decisions_local_runtime import _RUNTIMES, _Harness, _model, _Proc, _wait_for

from kiro_crew.decisions import local_runtime as lr
from kiro_crew.testing.wait import wait_until


@pytest.fixture(autouse=True)
def _seams(_floor_monkeypatch):
    _floor_monkeypatch.setattr(lr, "STOP_GRACE_SECS", 0.2)  # flake-ok: a short stop fallback
    _floor_monkeypatch.setattr(lr, "_port_free", lambda port: True)
    _floor_monkeypatch.setattr(lr.sys, "platform", "linux")
    _floor_monkeypatch.setattr("kiro_crew.env.resolve_uv", lambda: "/opt/uv")
    _floor_monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: None)
    yield
    while _RUNTIMES:
        _RUNTIMES.pop().deactivate(wait=True)


def _slow_log_reader(h: _Harness, seen: list[str]):
    read = h.runtime._log_tail

    def _log_tail(m):
        # The state a reader sees while the (here: slow) log read runs.
        seen.append(h.runtime.status()["state"])
        return read(m)

    return _log_tail


def _exits(procs: list[_Proc], count: int):
    """Spawn *count* servers that each exit once the runtime reports them running."""
    made = iter(range(count))

    def factory() -> _Proc:
        proc = _Proc()
        if next(made, None) is not None:
            procs.append(proc)
        return proc

    return factory


def _exit_once_running(h: _Harness, proc: _Proc) -> None:
    wait_until(
        lambda: h.runtime.status()["state"] == lr.STATE_RUNNING and proc in h.procs,
        describe=lambda: f"runtime stayed {h.runtime.status()}",
    )
    proc._exit()


def test_the_status_leaves_running_before_the_log_is_read(tmp_path) -> None:
    dying: list[_Proc] = []
    h = _Harness(tmp_path)
    h._proc_factory = _exits(dying, 1)
    seen: list[str] = []
    h.runtime._log_tail = _slow_log_reader(h, seen)  # type: ignore[method-assign]
    h.runtime.activate(_model(), 41031)
    wait_until(lambda: dying, describe=lambda: "no server was spawned")
    _exit_once_running(h, dying[0])
    wait_until(lambda: len(seen) >= 1, describe=lambda: f"seen={seen}")
    assert seen[0] == lr.STATE_STARTING


def test_the_last_allowed_exit_also_leaves_running_before_the_log_is_read(tmp_path) -> None:
    dying: list[_Proc] = []
    h = _Harness(tmp_path)
    h._proc_factory = _exits(dying, lr.MAX_FAILURES)
    seen: list[str] = []
    h.runtime._log_tail = _slow_log_reader(h, seen)  # type: ignore[method-assign]
    h.runtime.activate(_model(), 41032)
    for n in range(lr.MAX_FAILURES):
        wait_until(lambda: len(dying) > n, describe=lambda: f"spawned {len(dying)}")
        _exit_once_running(h, dying[n])
    s = _wait_for(h.runtime, "error")
    assert seen and lr.STATE_RUNNING not in seen
    # Legit: MAX_FAILURES still stops the runtime with its message and the log.
    assert f"stopped {lr.MAX_FAILURES} times in a row" in s["error"]
    assert "out of memory" in s["error"]


# ── legit uses that keep working ──


def test_a_restart_still_shows_the_log_tail_and_serves_again(tmp_path) -> None:
    dying: list[_Proc] = []
    h = _Harness(tmp_path)
    h._proc_factory = _exits(dying, 1)
    told: list[str] = []
    h.runtime.on_serving_change = lambda: told.append(h.runtime.status()["state"])
    errors: list[str] = []
    read = h.runtime._log_tail

    def _log_tail(m):
        errors.append(read(m))
        return errors[-1]

    h.runtime._log_tail = _log_tail  # type: ignore[method-assign]
    h.runtime.activate(_model(), 41033)
    wait_until(lambda: dying, describe=lambda: "no server was spawned")
    _exit_once_running(h, dying[0])
    wait_until(lambda: len(h.spawns) >= 2, describe=lambda: f"spawns={len(h.spawns)}")
    _wait_for(h.runtime, "running")
    with h.runtime._lock:
        assert h.runtime._status.failures == 1
    assert errors and "out of memory" in errors[0]
    # The backoff for the first exit, unchanged.
    assert lr.RESTART_BACKOFF_SECS[0] in h.sleeps
    # Told once when it stops answering and once when it answers again.
    wait_until(lambda: len(told) >= 3, describe=lambda: f"told={told}")
    assert told == ["running", "starting", "running"]


def test_a_healthy_server_stays_running(tmp_path) -> None:
    h = _Harness(tmp_path)
    h.runtime.activate(_model(), 41034)
    s = _wait_for(h.runtime, "running")
    assert s["error"] in (None, "")
    assert len(h.spawns) == 1
