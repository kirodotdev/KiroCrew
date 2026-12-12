"""Memory levers on the agent cgroup scopes and slice.

1. A kernel kill of one process in an AcpRuntime engine's scope leaves the engine
   and its other sessions running (main's ``OOMPolicy=continue``, on every scope);
   with the runtime fabric on, a kernel kill of an engine scope's root still ends
   that scope, as systemd's default did.
2. The slice's default ``memory.max`` leaves a fixed room outside it on a small
   host, and a scope's default line never sits above the slice's.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.acp import runtime_liveness
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),  # the fabric's own behaviour
    # Its two real scopes run one after the other, on one worker.
    pytest.mark.xdist_group("scope_oom_levers"),
]

_LINUX_ONLY = pytest.mark.skipif(
    sys.platform != "linux", reason="cgroup v2 and oom_score_adj are Linux only"
)
_MIB = 1024 * 1024
_UNIT = "kirocrew-rt-0123456789abcdef.scope"


# ── lever 2: the slice leaves room outside it ────────────────────────────────


def _defaults_for(total_mib: int) -> tuple[int, int]:
    import kiro_crew.sandbox as sb

    pages = total_mib * _MIB // 4096
    with patch("os.sysconf", side_effect=lambda n: pages if "PHYS" in n else 4096):
        return sb._default_max_total_memory_mb(), sb._default_max_memory_mb()


@pytest.mark.skipif(sys.platform == "win32", reason="os.sysconf is POSIX")
@pytest.mark.parametrize(
    "total_mib, slice_mb, scope_mb",
    [
        (7_779, 4_707, 4_707),  # the X4-8 host: 0.80 gave 6,223 and 0.65 gave 5,056
        (12_288, 9_216, 7_987),
        (16_384, 13_107, 10_649),  # 16 GiB and up: unchanged
        (32_768, 26_214, 21_299),
        (4_096, 2_048, 2_048),  # never under half the RAM
    ],
)
def test_the_slice_keeps_a_fixed_room_and_a_scope_stays_under_it(total_mib, slice_mb, scope_mb):
    slice_default, scope_default = _defaults_for(total_mib)
    assert (slice_default, scope_default) == (slice_mb, scope_mb)
    assert scope_default <= slice_default


@pytest.mark.skipif(sys.platform == "win32", reason="os.sysconf is POSIX")
def test_every_host_size_keeps_high_under_max_and_large_hosts_unchanged():
    """2,048 to 131,072 MiB: slice MemoryHigh < memory.max, scope <= slice, and
    from 15,360 MiB all three keep their earlier values."""
    import kiro_crew.sandbox as sb
    import kiro_crew.sandbox_slice as ss

    pages = [0]
    with patch("os.sysconf", side_effect=lambda n: pages[0] if "PHYS" in n else 4096):
        for total_mib in range(2_048, 131_073):
            pages[0] = total_mib * _MIB // 4096
            total = total_mib * _MIB
            high, top = ss._default_slice_memory_high_mb(), sb._default_max_total_memory_mb()
            scope = sb._default_max_memory_mb()
            assert high < top and scope <= top, total_mib
            if total_mib >= 15_360:
                old = (
                    int(total * 0.75) // _MIB,
                    int(total * 0.80) // _MIB,
                    int(total * 0.65) // _MIB,
                )
                assert (high, top, scope) == old, total_mib


# ── lever 1a: main's OOMPolicy=continue keeps an engine through a tool kill ──


def _scope_argv() -> list[str]:
    import kiro_crew.sandbox as sb

    with (
        patch("kiro_crew.sandbox._probe_cgroup_scope", return_value=(True, "ok")),
        patch("kiro_crew.sandbox._cgroup_limits_from_config", return_value=(8192, 8192, 50, 0)),
        patch("kiro_crew.sandbox._cpu_controller_delegated", return_value=False),
        patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"),
    ):
        return sb.cgroup_scope_argv(["engine"])


def test_each_test_starts_with_the_probe_answered_no():
    """The test floor (``conftest_resets_sandbox``) resets the once-per-process state,
    so no test sees another's probe answer or scope stop."""
    import kiro_crew.sandbox as sb

    assert sb._SCOPE_OOM_POLICY_OK is False
    assert not runtime_liveness._SCOPE_STOPS


# ── lever 1b: a scope whose root the kernel killed is still stopped ──────────


def _instance_dir(tmp_path: Path, oom_kill: str | None, nested: bool = False) -> Path:
    scope = tmp_path / ("kirocrew-agents-abc-p1.slice" if nested else "") / _UNIT
    if oom_kill is not None:
        scope.mkdir(parents=True)
        (scope / "memory.events").write_text(
            f"low 0\nhigh 0\nmax 4\noom 1\noom_kill {oom_kill}\noom_group_kill 0\n",
            encoding="utf-8",
        )
    return tmp_path


@pytest.mark.parametrize(
    "oom_kill, nested, stopped",
    [("1", False, True), ("2", True, True), ("0", False, False), (None, False, False)],
)
def test_only_a_scope_that_saw_an_oom_kill_is_stopped(
    tmp_path, monkeypatch, oom_kill, nested, stopped
):
    from kiro_crew import session_scope_reap

    base = _instance_dir(tmp_path, oom_kill, nested)
    stops: list[str] = []
    monkeypatch.setattr(session_scope_reap, "_instance_scope_dir", lambda: (base, ""))
    monkeypatch.setattr(
        session_scope_reap, "_systemctl_stop", lambda unit: stops.append(unit) or True
    )
    runtime_liveness._stop_scope_if_oom_killed(_UNIT)
    assert stops == ([_UNIT] if stopped else [])


def _runtime(returncode: int) -> tuple[AcpRuntime, MagicMock]:
    rt = AcpRuntime(work_dir="/tmp")
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.returncode = None
    proc.pid = _UNALLOCATABLE_PID
    proc.wait = AsyncMock(return_value=returncode)
    rt._process, rt._pid, rt._initialized = proc, _UNALLOCATABLE_PID, True
    rt._scope_unit = _UNIT
    return rt, proc


@pytest.fixture
def held_stop(monkeypatch):
    """The stop, held open until the test releases it, as an 8 s teardown would be."""
    release = threading.Event()
    calls: list[str] = []

    def stop(unit: str) -> None:
        calls.append(unit)
        assert release.wait(30)

    monkeypatch.setattr(runtime_liveness, "_stop_scope_if_oom_killed", stop)
    try:
        yield release, calls
    finally:
        release.set()


@pytest.mark.skipif(sys.platform != "linux", reason="the stop is Linux only")
@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["exit_watch", "reader_eof"])
async def test_the_stop_runs_once_beside_its_caller(held_stop, caller):
    release, calls = held_stop
    rt, proc = _runtime(1)
    proc.returncode = 1
    if caller == "reader_eof":
        proc.stdout.feed_eof()
        task = asyncio.ensure_future(rt._reader_loop())
    else:
        task = asyncio.ensure_future(rt._exit_watch_loop())
    # The caller finishes while the stop is still held: it neither waits for it
    # nor is cancelled by it.
    await await_until(task)
    assert not task.cancelled()
    await rt._retire_tracking_after_exit()
    stops = set(runtime_liveness._SCOPE_STOPS)
    assert len(stops) == 1
    await await_until(asyncio.ensure_future(asyncio.to_thread(lambda: len(calls) == 1 or None)))
    release.set()
    await await_until(asyncio.ensure_future(asyncio.gather(*stops)))
    assert calls == [_UNIT]
    assert not runtime_liveness._SCOPE_STOPS


@pytest.mark.skipif(sys.platform != "linux", reason="the stop is Linux only")
@pytest.mark.asyncio
async def test_an_expected_death_schedules_no_stop(held_stop):
    _release, calls = held_stop
    rt, proc = _runtime(0)
    rt._mark_dead("killed (provider shutdown)", expected=True)
    proc.returncode = 0
    await rt._retire_tracking_after_exit()
    assert not runtime_liveness._SCOPE_STOPS
    assert calls == []


# ── real scopes (needs a systemd user session) ───────────────────────────────
# Two scopes, one per scenario: the kernel kills a tool in one and the root in the other.


def _run_in_scope(rng, real_slice: str, script: str, *props: str) -> tuple[int, str]:
    # The pid keeps two runs on one user manager apart; the rest replays per test.
    unit = f"kirocrew-rt-{os.getpid():08x}{rng.getrandbits(32):08x}.scope"
    systemd_run = shutil.which("systemd-run")
    assert systemd_run
    argv = [systemd_run, "--user", "--scope", "-q", "--unit", unit, f"--slice={real_slice}"]
    for prop in ("MemoryMax=96M", "MemorySwapMax=0", *props):
        argv += ["-p", prop]
    # No pipes: a child left in the scope would hold them open past the root's exit.
    quiet = subprocess.DEVNULL
    done = subprocess.run(
        [*argv, "--", "sh", "-c", script],
        stdin=quiet,
        stdout=quiet,
        stderr=quiet,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.returncode, unit


def _stop_unit(unit: str) -> None:
    systemctl = shutil.which("systemctl")
    if systemctl:
        os.waitpid(
            os.posix_spawn(systemctl, [systemctl, "--user", "stop", "-q", unit], os.environ), 0
        )


_GROW = "python3 -c 'b = bytearray(400 * 1024 * 1024)'"


def _policy_or_skip(monkeypatch) -> str:
    """The engine scope's policy property (main's probe), or a skip where this systemd
    refuses it."""
    import kiro_crew.sandbox as sb

    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    if not sb.probe_scope_oom_policy():
        pytest.skip("this host's systemd-run does not take OOMPolicy on a scope")
    engine = sb.name_scope_unit(_scope_argv(), "abc123")
    return engine[engine.index("OOMPolicy=continue")]


@_LINUX_ONLY
def test_a_tool_killed_by_the_kernel_leaves_its_engine_running(
    real_user_session, monkeypatch, seeded_rng
):
    import kiro_crew.sandbox as sb

    policy = _policy_or_skip(monkeypatch)
    rc, unit = _run_in_scope(seeded_rng, sb._agents_slice_name(), f"{_GROW}; echo tool=$?", policy)
    _stop_unit(unit)
    assert rc == 0  # the engine (sh) outlived its killed tool and exited on its own


@_LINUX_ONLY
@pytest.mark.parametrize(
    "script, stopped",
    [
        (f"sleep 600 & exec {_GROW}", True),  # the root itself OOM-killed, a child left
        ("sleep 600 & kill -9 $$", False),  # killed -9 by someone else: no OOM kill
        ("sleep 600 & exit 1", False),  # a plain exit with a child left
    ],
)
def test_a_scope_is_stopped_only_when_the_kernel_killed_its_root(
    real_user_session, monkeypatch, seeded_rng, script, stopped
):
    import kiro_crew.sandbox as sb
    from kiro_crew import session_scope_reap

    stops: list[str] = []
    monkeypatch.setattr(
        session_scope_reap, "_systemctl_stop", lambda unit: stops.append(unit) or True
    )
    _rc, unit = _run_in_scope(
        seeded_rng, sb._agents_slice_name(), script, _policy_or_skip(monkeypatch)
    )
    try:
        runtime_liveness._stop_scope_if_oom_killed(unit)
    finally:
        _stop_unit(unit)
    assert stops == ([unit] if stopped else [])


def _answering_probe(monkeypatch, runs: list[list[str]]) -> None:
    """main's probe, its ``systemd-run`` answered yes without a real one."""
    import kiro_crew.sandbox_slice as ss

    monkeypatch.setattr(
        ss.subprocess,
        "run",
        lambda argv, **kw: runs.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""),
    )


@_LINUX_ONLY
def test_the_first_engine_scope_carries_the_policy_before_any_answer(monkeypatch):
    """With the fabric on, the engine launch asks main's probe before it builds the
    scope, so the first engine scope after a boot already carries the policy."""
    import kiro_crew.sandbox as sb
    from kiro_crew.acp import runtime as runtime_facade
    from kiro_crew.acp import runtime_spawn_launch

    runs: list[list[str]] = []
    _answering_probe(monkeypatch, runs)
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    monkeypatch.setattr(runtime_facade, "cgroup_scope_argv", lambda argv: _scope_argv())
    argv = runtime_spawn_launch._launch_tools().cgroup_scope_argv(["engine"])
    assert argv.count("OOMPolicy=continue") == 1
    assert len(runs) == 1 and "OOMPolicy=continue" in runs[0]


@_LINUX_ONLY
def test_a_probe_that_cannot_answer_never_fails_an_engine_start(monkeypatch):
    """main's probe times out (a user manager that does not answer): the engine scope is
    built as ``cgroup_scope_argv`` builds it, with no policy, and nothing raises."""
    import kiro_crew.sandbox as sb
    import kiro_crew.sandbox_slice as ss
    from kiro_crew.acp import runtime as runtime_facade
    from kiro_crew.acp import runtime_spawn_launch

    def _times_out(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout", 10))

    monkeypatch.setattr(ss.subprocess, "run", _times_out)
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_PROBED_AT", __import__("time").monotonic())
    built: list[list[str]] = []
    monkeypatch.setattr(
        runtime_facade,
        "cgroup_scope_argv",
        lambda argv: built.append(_scope_argv()) or built[-1],
    )
    argv = runtime_spawn_launch._launch_tools().cgroup_scope_argv(["engine"])
    assert argv == built[0] and "OOMPolicy=continue" not in argv
    assert sb._SCOPE_OOM_POLICY_OK is None
