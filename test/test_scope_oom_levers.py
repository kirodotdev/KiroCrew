"""Memory levers on the agent cgroup scopes and slice.

1. A kernel kill of one process in an AcpRuntime engine's scope leaves the engine
   and its other sessions running (main's ``OOMPolicy=continue``, on every scope).
2. The slice's default ``memory.max`` leaves a fixed room outside it on a small
   host, and a scope's default line never sits above the slice's.
"""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import sys
from unittest.mock import patch

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),  # the fabric's own behaviour
    # Its two real scopes run one after the other, on one worker.
    pytest.mark.xdist_group("scope_oom_levers"),
]

_LINUX_ONLY = pytest.mark.skipif(
    sys.platform != "linux", reason="cgroup v2 and oom_score_adj are Linux only"
)
_MIB = 1024 * 1024


# ── lever 2: the slice leaves room outside it ────────────────────────────────


@pytest.fixture
def no_pod(monkeypatch):
    """A host of its own: in a pod the pod's memory policy answers."""
    monkeypatch.delenv("KIROCREW_POD", raising=False)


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
def test_the_slice_keeps_a_fixed_room_and_a_scope_stays_under_it(
    no_pod, total_mib, slice_mb, scope_mb
):
    slice_default, scope_default = _defaults_for(total_mib)
    assert (slice_default, scope_default) == (slice_mb, scope_mb)
    assert scope_default <= slice_default


@pytest.mark.skipif(sys.platform == "win32", reason="os.sysconf is POSIX")
def test_every_host_size_keeps_high_under_max_and_large_hosts_unchanged(no_pod):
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
    so no test sees another's probe answer."""
    import kiro_crew.sandbox as sb

    assert sb._SCOPE_OOM_POLICY_OK is False


# ── real scopes (needs a systemd user session) ───────────────────────────────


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


_GROW = shlex.join([sys.executable, "-c", "b = bytearray(400 * 1024 * 1024)"])
#: The scope's own exit status where the kernel holds no memory line for it.
_NO_LIMIT = 77
#: The engine (sh) ends well only when it saw its tool die of the kernel's SIGKILL, and
#: starts no tool where its cgroup has not the 96 MiB line it was asked for.
_KILLED = (
    "own=/sys/fs/cgroup$(sed -n 's/^0:://p' /proc/self/cgroup); "
    f'[ "$(cat "$own/memory.max")" = {96 * _MIB} ] || exit {_NO_LIMIT}; '
    f"{_GROW}; test $? -eq {128 + getattr(signal, 'SIGKILL', 9)}"
)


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
    rc, unit = _run_in_scope(seeded_rng, sb._agents_slice_name(), _KILLED, policy)
    _stop_unit(unit)
    if rc == _NO_LIMIT:
        pytest.skip("no memory limit holds on a user scope here (no delegated controller)")
    assert rc == 0  # the engine (sh) outlived its killed tool and exited on its own


def _systemd_installed(monkeypatch) -> None:
    """The binaries the probe and the wrapper name, whatever this host has."""
    import kiro_crew.sandbox_slice as ss

    monkeypatch.setattr(ss.platform_compat, "trusted_system_bin", lambda name: f"/usr/bin/{name}")


def _answering_probe(monkeypatch, runs: list[list[str]]) -> None:
    """main's probe, its ``systemd-run`` answered yes without a real one."""
    import kiro_crew.sandbox_slice as ss

    _systemd_installed(monkeypatch)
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
        timed_out.append(argv)
        raise subprocess.TimeoutExpired(argv, kw.get("timeout", 10))

    timed_out: list[list[str]] = []
    _systemd_installed(monkeypatch)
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
    assert timed_out and argv == built[0] and "OOMPolicy=continue" not in argv
    assert sb._SCOPE_OOM_POLICY_OK is None
