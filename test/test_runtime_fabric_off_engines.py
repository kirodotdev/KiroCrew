"""With the runtime fabric off, engines and the host behave as on main (MAIN_BASE).

Each test runs with the fabric off (the default for a test) and pins main's
answer for one behaviour the fabric changes: no hibernation, the slice and scope
memory lines with no host room, main's ``OOMPolicy`` property and nothing more, the
same CPU weight for every engine, a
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
from test_scope_oom_levers import _defaults_for
from test_session_hibernate import KEY, TIMEOUT, _idle_for, _manager, _turn

from kiro_crew.acp.liveness import VERDICT_WORKING
from kiro_crew.session_idle_clock import AUTOMATED_HIBERNATE_AFTER_SECS, HIBERNATE_AFTER_SECS

# MAIN_BASE value: sandbox.cgroup_scope_argv(["kiro-cli", "acp"]) under _scope_argv's patches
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
@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("automated", [False, True])
async def test_an_idle_kas_session_keeps_its_idle_timeout(automated, remote, monkeypatch):
    """Red before the gate: the session left its process past the hibernation window.

    A session working in a remote workspace (the fabric-on hold
    ``session_hibernate.workspace_hold``) is no different here: main's sweep runs.
    """
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import session_environment as se
    from kiro_crew.metrics.usage_attrs import TRIGGER_CRON, TRIGGER_USER

    if remote:
        monkeypatch.setitem(se._remote_workspaces, KEY, ("rfbox", "/home/user/work"))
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
    # MAIN_BASE value: (_default_slice_memory_high_mb, _default_max_total_memory_mb,
    # _default_max_memory_mb) at each host size
    [
        (4_096, (3_072, 3_276, 2_662)),
        (7_779, (5_834, 6_223, 5_056)),
        (12_288, (9_216, 9_830, 7_987)),
    ],
)
def test_small_hosts_keep_mains_slice_and_scope_lines(total_mib, main_lines, monkeypatch):
    """Slice MemoryHigh, slice memory.max and a scope's MemoryMax, as main computes
    them. Red before the gate: the host room lowered all three."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import kiro_crew.sandbox_slice as ss

    with patch("os.sysconf", side_effect=lambda n: total_mib * 256 if "PHYS" in n else 4096):
        high = ss._default_slice_memory_high_mb()
    assert (high, *_defaults_for(total_mib)) == main_lines


@pytest.mark.skipif(sys.platform != "linux", reason="systemd scopes are Linux only")
def test_the_scope_argv_is_mains(monkeypatch):
    """Off, every scope's argv is main's: main's ``OOMPolicy=continue`` once its probe
    answered yes, nothing more, and naming the engine scope adds no property."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import kiro_crew.sandbox as sb

    argv = _scope_argv()
    assert _without_slice(argv) == _MAIN_SCOPE_ARGV
    monkeypatch.setattr(sb, "_SCOPE_OOM_POLICY_OK", True)
    argv = _scope_argv()
    assert argv.count("OOMPolicy=continue") == 1
    assert sb.name_scope_unit(argv, "abc123").count("OOMPolicy=continue") == 1


@pytest.mark.skipif(sys.platform != "linux", reason="systemd scopes are Linux only")
def test_a_background_engine_takes_every_engines_cpu_weight(monkeypatch):
    """Red before the gate: a background engine's scope read ``CPUWeight=1``."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import kiro_crew.sandbox as sb

    argv = _scope_argv()
    assert sb.background_scope_argv(argv) == argv


@pytest.mark.asyncio
async def test_a_tracked_shell_child_is_consulted_on_every_wake(
    clock, proc, monkeypatch  # noqa: F811
):
    """Red before the gate: after two steady readings the next waited check_after_secs."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _add_child(proc)
    turn = _Turn(clock, proc)
    events = await turn.run(600.0)
    assert events[-1].stop_reason == "timeout"
    assert {v for _, v in turn.readings} == {VERDICT_WORKING}
    assert turn.consults == _every(_FIRST, _POLL, turn.consults[-1])
    assert len(turn.consults) > 100


@pytest.mark.asyncio
async def test_a_persons_clear_respawns_as_main_did(monkeypatch):
    """Red before the gate: the respawn was scheduled as the owner's return to the chat."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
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


# -- the admission core (lane L3): main's objects, and no fabric module bound -----


def test_off_the_embed_admission_is_mains_semaphore(monkeypatch):
    """Red before the seam: the memory admission was ``cpu_lane.PriorityCountingSemaphore``."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import asyncio

    from kiro_crew import executors

    async def kind() -> type:
        return type(executors._memory_admission(asyncio.get_running_loop()))

    # MAIN_BASE value: type(executors._memory_admission(loop)).__name__ == "Admission"
    from kiro_crew.embed_admission_wait import Admission

    assert asyncio.run(kind()) is Admission


def test_off_a_recall_query_in_a_normal_work_embeds_interactive(monkeypatch):
    """Main passes ``PRIORITY_INTERACTIVE`` at every query embed. Red before the seam:
    a query inside a work carrying ``PRIORITY_NORMAL`` queued at NORMAL."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import embeddings_settings as es

    previous = es.embedding_work.get()
    es.embedding_work.set(es.EmbeddingWork(priority=es.PRIORITY_NORMAL, deadline=None))
    try:
        assert es.query_priority() == es.PRIORITY_INTERACTIVE
    finally:
        es.embedding_work.set(previous)


def test_off_an_embed_call_adds_no_steps_to_a_timed_turn(monkeypatch):
    """Main hands the pool ``functools.partial(func, ...)``. Red before the seam: the
    ``turn_timing.pool_call`` wrap added ``embed.queued``/``embed.running`` steps."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import asyncio

    from kiro_crew import executors, turn_timing

    monkeypatch.setattr(turn_timing, "ENABLED", True)

    async def one_call() -> tuple[int, dict]:
        turn_timing.begin("dashboard:chat-1-1", "dashboard")
        return await executors.run_in_embed_pool(lambda: 7), turn_timing._current.get()

    result, rec = asyncio.run(one_call())
    # MAIN_BASE value (KIROCREW_TURN_TIMING=1): result 7, "steps" not in the record
    assert result == 7 and "steps" not in rec


_ADAPTIVE = {
    "enabled": True,
    "mode": "aimd",
    "effective_exec_cap": 4,
    "exec_ceiling": 8,
    "spawn_gate_capacity": 2,
    "gate_ceiling": 4,
}


def test_off_the_adaptive_state_is_the_controllers_own(monkeypatch):
    """Main returns the controller's state as it is. Red with the seam's switch read
    forced on: a ``learned_throttle_cap`` block and its summary line were added."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import resource_status

    with patch("kiro_crew.adaptive.controller.current_state", lambda: dict(_ADAPTIVE)):
        state = resource_status.adaptive_state()
        lines = resource_status.adaptive_summary_lines()
    # MAIN_BASE values, for this controller state
    assert state == _ADAPTIVE
    assert lines == [
        "Adaptive concurrency (enforced beneath the user cap):",
        "  Mode: aimd   Execution cap: 4/8   MCP spawn gate: 2/4 (active)",
    ]


def test_off_windows_does_not_warn_about_the_background_weight(monkeypatch, caplog):
    """Main has no ``background_cpu_weight``, so a stored one is not named. Red with the
    seam's switch read forced on: the inert-keys warning named it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import sandbox_slice

    monkeypatch.setattr(sandbox_slice, "_WINDOWS_INERT_LIMITS_WARNED", False)
    raw = {"resource_limits": {"background_cpu_weight": 10}}
    with (
        patch("kiro_crew.config.loader._raw_config", return_value=raw),
        caplog.at_level("DEBUG"),
    ):
        sandbox_slice._warn_windows_inert_resource_limits_once()
    # MAIN_BASE value: no warning is logged
    assert [r for r in caplog.records if "not enforced on Windows" in r.getMessage()] == []


@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("kiro_crew.session_parts.claims", ("AGENT_BUDGET", "cpu_lane", "start_pause")),
        ("kiro_crew.acp.launch", ("child_spawn_record", "scope_slice_of")),
        ("kiro_crew.acp.runtime_start", ("limits_off",)),
        ("kiro_crew.cold_start_sizing", ("limits_off",)),
        ("kiro_crew.recall_pool", ("limits_off",)),
    ],
)
def test_main_modules_bind_no_fabric_module_at_import(module, names):
    """Red before the seams: these main modules imported a fabric module at their top."""
    import importlib

    mod = importlib.import_module(module)
    assert [n for n in names if hasattr(mod, n)] == []


def test_off_no_session_keeps_a_kas_engine_of_its_own(monkeypatch):
    """Main has no own-engine placement. Red without ``own_scope``'s early return:
    the placement's lookups ran with the switch off."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import turn_class

    with patch(
        "kiro_crew.crewmate_harness.route_pin",
        side_effect=AssertionError("the placement was read with the fabric off"),
    ):
        answers = [
            turn_class.own_scope(key, "kas")
            for key in ("dashboard:chat-1-1", "cron:job-1", "subagent:abc")
        ]
    assert answers == [False, False, False]
