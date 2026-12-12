"""With the runtime fabric off, engines and the host behave as on main (7be16d2b480).

Each test runs with the fabric off (the default for a test) and pins main's
answer for one behaviour the fabric changes: no hibernation, the slice and scope
memory lines with no host room, main's ``OOMPolicy`` property and nothing more, the
same CPU weight for every engine, no scope stop after an OOM-killed root, a
consult on every wake, and a person's ``/clear`` respawn left a background start.
The fabric-on side is pinned by each behaviour's own suite.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_acp_tool_working_consult_pace import (  # noqa: F401 - fixtures used by name
    _FIRST,
    _POLL,
    _add_child,
    _every,
    _Turn,
    clock,
    proc,
)
from test_scope_oom_levers import _defaults_for, _runtime, held_stop  # noqa: F401
from test_session_hibernate import KEY, TIMEOUT, _idle_for, _manager, _turn

from kiro_crew.acp import runtime_liveness
from kiro_crew.acp.liveness import VERDICT_WORKING
from kiro_crew.session_idle_clock import AUTOMATED_HIBERNATE_AFTER_SECS, HIBERNATE_AFTER_SECS

_MAIN_SCOPE_ARGV = [
    "/usr/bin/systemd-run",
    "--user",
    "--scope",
    "--collect",
    "-q",
    "-p",
    "TasksMax=8192",
    "-p",
    "MemoryMax=8192M",
    "-p",
    "MemoryHigh=7372M",
    "-p",
    "MemorySwapMax=0",
    "-p",
    "CPUWeight=50",
    "--",
    "kiro-cli",
    "acp",
]


def _scope_argv() -> list[str]:
    import kiro_crew.sandbox as sb

    with (
        patch("kiro_crew.sandbox._probe_cgroup_scope", return_value=(True, "ok")),
        patch("kiro_crew.platform_compat.trusted_system_bin", return_value="/usr/bin/systemd-run"),
        patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"),
        patch("kiro_crew.sandbox._cpu_controller_delegated", return_value=True),
        patch("kiro_crew.sandbox._cgroup_limits_from_config", return_value=(8192, 8192, 50, 0)),
        patch("kiro_crew.config.loader._raw_config", return_value={}),
    ):
        return sb.cgroup_scope_argv(["kiro-cli", "acp"])


def _without_slice(argv: list[str]) -> list[str]:
    return [a for a in argv if not a.startswith("--slice=")]


@pytest.mark.asyncio
@pytest.mark.parametrize("automated", [False, True])
async def test_an_idle_kas_session_keeps_its_idle_timeout(automated):
    """Red before the gate: the session left its process past the hibernation window."""
    from kiro_crew.metrics.usage_attrs import TRIGGER_CRON, TRIGGER_USER

    manager, expired = _manager()
    await _turn(manager, TRIGGER_CRON if automated else TRIGGER_USER)
    await _idle_for(manager, max(HIBERNATE_AFTER_SECS, AUTOMATED_HIBERNATE_AFTER_SECS) + 60)
    await manager._expire_idle(TIMEOUT)
    assert KEY in manager._sessions
    assert expired == [] and manager._cleanup.state.hibernated == {}
    await manager.close_all()


@pytest.mark.skipif(sys.platform == "win32", reason="os.sysconf is POSIX")
@pytest.mark.parametrize(
    "total_mib, main_lines",
    [
        (4_096, (3_072, 3_276, 2_662)),
        (7_779, (5_834, 6_223, 5_056)),
        (12_288, (9_216, 9_830, 7_987)),
    ],
)
def test_small_hosts_keep_mains_slice_and_scope_lines(total_mib, main_lines):
    """Slice MemoryHigh, slice memory.max and a scope's MemoryMax, as main computes
    them. Red before the gate: the host room lowered all three."""
    import kiro_crew.sandbox_slice as ss

    with patch("os.sysconf", side_effect=lambda n: total_mib * 256 if "PHYS" in n else 4096):
        high = ss._default_slice_memory_high_mb()
    assert (high, *_defaults_for(total_mib)) == main_lines


@pytest.mark.skipif(sys.platform != "linux", reason="systemd scopes are Linux only")
def test_the_scope_argv_is_mains(monkeypatch):
    """Off, every scope's argv is main's: main's ``OOMPolicy=continue`` once its probe
    answered yes, nothing more, and naming the engine scope adds no property."""
    import kiro_crew.sandbox as sb

    argv = _scope_argv()
    assert _without_slice(argv) == _MAIN_SCOPE_ARGV
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", True)
    argv = _scope_argv()
    assert argv.count("OOMPolicy=continue") == 1
    assert sb.name_scope_unit(argv, "abc123").count("OOMPolicy=continue") == 1


@pytest.mark.skipif(sys.platform != "linux", reason="systemd scopes are Linux only")
def test_a_background_engine_takes_every_engines_cpu_weight():
    """Red before the gate: a background engine's scope read ``CPUWeight=1``."""
    import kiro_crew.sandbox as sb

    argv = _scope_argv()
    assert sb.background_scope_argv(argv) == argv


@pytest.mark.skipif(sys.platform != "linux", reason="the stop is Linux only")
@pytest.mark.asyncio
async def test_an_oom_killed_root_schedules_no_scope_stop(held_stop):  # noqa: F811
    """Red before the gate: the gateway scheduled a stop of the dead root's scope."""
    _release, calls = held_stop
    rt, proc_ = _runtime(1)
    proc_.returncode = 1
    await rt._retire_tracking_after_exit()
    assert not runtime_liveness._SCOPE_STOPS
    assert calls == []


@pytest.mark.asyncio
async def test_a_tracked_shell_child_is_consulted_on_every_wake(clock, proc):  # noqa: F811
    """Red before the gate: after two steady readings the next waited check_after_secs."""
    _add_child(proc)
    turn = _Turn(clock, proc)
    events = await turn.run(600.0)
    assert events[-1].stop_reason == "timeout"
    assert {v for _, v in turn.readings} == {VERDICT_WORKING}
    assert turn.consults == _every(_FIRST, _POLL, turn.consults[-1])
    assert len(turn.consults) > 100


@pytest.mark.asyncio
async def test_a_persons_clear_respawns_as_main_did():
    """Red before the gate: the respawn was scheduled as the owner's return to the chat."""
    from kiro_crew.acp_backends import ACP_BACKEND_CODEX
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import slash_commands

    slot = MagicMock()
    slot._pending_discard_conversation_key = None
    slot.set_todo = MagicMock(return_value=False)
    spawn = MagicMock()
    with (
        patch.object(slash_commands, "_reset_conversation", AsyncMock()),
        patch.object(chat_runner, "_consume_pending_reset", AsyncMock(return_value=True)),
        patch.object(chat_runner, "schedule_eager_spawn", spawn),
    ):
        await chat_runner._answer_slash_for_harness(
            MagicMock(), slot, "dashboard:chat-1-1", "/clear", ACP_BACKEND_CODEX, "/clear", True
        )
    spawn.assert_called_once()
    assert spawn.call_args.kwargs.get("focus_resume", False) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", ["0", "1"])
async def test_session_new_takes_the_loop_gate_only_with_the_fabric_off(monkeypatch, fabric):
    """Off: ``session/new`` asks the loop's one gate and never the per-runtime gate.
    On: the per-runtime gate, never the loop's. Red off before the gate."""
    from test_session_start_gate import _make_runtime

    import kiro_crew.acp.runtime as runtime_mod

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    asked: list[str] = []

    class _RefusingGate:
        async def acquire(self, priority=None):
            raise RuntimeError("not admitted in this test")

    async def _loop_gate():
        asked.append("loop")
        return _RefusingGate()

    def _runtime_gate(_runtime):
        asked.append("runtime")
        return _RefusingGate()

    monkeypatch.setattr(runtime_mod, "session_start_gate", _loop_gate)
    monkeypatch.setattr(runtime_mod, "runtime_session_start_gate", _runtime_gate)
    rt, _reader, _ = _make_runtime()
    with pytest.raises(RuntimeError, match="not admitted"):
        await rt.create_session(cwd="/w")
    assert asked == (["runtime"] if fabric == "1" else ["loop"])
    assert rt._session_inits_in_flight == 0


@pytest.mark.skipif(sys.platform != "linux", reason="systemd scopes are Linux only")
def test_the_engine_launch_asks_no_probe(monkeypatch):
    """Off, the engine launch's scope builder is main's ``cgroup_scope_argv``: the same
    argv and no probe asked."""
    import time

    import kiro_crew.sandbox as sb
    import kiro_crew.sandbox_slice as ss
    from kiro_crew.acp import runtime as runtime_facade
    from kiro_crew.acp import runtime_spawn_launch
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    asked: list[object] = []
    monkeypatch.setattr(ss, "probe_scope_oom_policy", lambda: asked.append(1))
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", None)
    # Main's background probe was just started, so the builder starts no other.
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_PROBED_AT", time.monotonic())
    monkeypatch.setattr(runtime_facade, "cgroup_scope_argv", lambda argv: _scope_argv())
    argv = runtime_spawn_launch._launch_tools().cgroup_scope_argv(["engine"])
    assert argv == _scope_argv() and asked == []
