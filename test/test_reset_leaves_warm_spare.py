"""A warm spare is ended only by the table, and a reset of its last holder keeps none.

The provider's shutdown of the last chat on a shared KAS process keeps that process
as the spare (``RuntimeOwnership.release(..., keep_spare=True)``). A reset then read
it as a survivor of its shutdown and SIGKILLed it about 100 ms after
``session/close``, while the engine was still releasing the session's lease. The
lock file the kill left made the next engine refuse the same session for 30 s ("This
session is loaded in another program"). The table's own paths end a spare: its idle
timer through ``runtime.kill`` (SIGTERM first), or a joiner claiming it.

A reset that is the last holder of its engine wants a fresh process (an RSS recycle, the
circuit breaker, a slot Reload, a hibernation), so it closes the engine to joins first:
``keep`` refuses it and the release ends it by its own kill, SIGTERM and the grace.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.runtime_ownership as ro
from kiro_crew import runtime_spare
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.session_lifecycle_parts.teardown import _pid_is_still_held
from kiro_crew.session_parts.policy import _CIRCUIT_BREAKER_THRESHOLD
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

#: The spare and the close to joins on reset are the runtime fabric's (main keeps no spare).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_PIDS = itertools.count(UNALLOCATABLE_PID + 7000)
_CHILD = UNALLOCATABLE_PID + 6999


class _Runtime:
    def __init__(self, backend: str = ACP_BACKEND_KAS) -> None:
        self.acp_backend = backend
        self.pid = next(_PIDS)
        self.alive = True
        self.kills: list[bool] = []
        self.killed = asyncio.Event()
        # The process: gone once a kill the gate allowed has run (or never, for one
        # that dies as a runtime but whose process is still there to reap).
        self.exists = True
        self.outlives_kill = False

    def is_alive(self) -> bool:
        return self.alive

    async def kill(self, *, expected: bool, reason: str) -> None:
        # The real ``AcpRuntime.kill`` asks the ownership gate before it signals.
        allowed = ro.authorize_runtime_kill(self, reason=reason, caller="test")
        self.kills.append(allowed)
        if allowed:
            self.alive = False
            self.exists = self.outlives_kill
        self.killed.set()


@pytest.fixture(autouse=True)
def _table() -> Iterator[None]:
    ro._reset_for_tests()
    yield
    for entry in list(ro.RUNTIME_OWNERSHIP._entries):
        if entry.spare_timer is not None:
            entry.spare_timer.cancel()
    ro._reset_for_tests()


async def _placed(runtime: _Runtime, key: str = "dashboard:chat-1-1") -> ro.Acquisition:
    async def spawn() -> _Runtime:
        return runtime

    return await ro.RUNTIME_OWNERSHIP.acquire("k", key, spawn, cap=16)


# ── The survivor check and the gate ──


@pytest.mark.asyncio
async def test_the_reset_survivor_check_counts_a_kept_spare_as_held():
    rt = _Runtime()
    acq = await _placed(rt)
    assert await ro.RUNTIME_OWNERSHIP.release(acq.lease, keep_spare=True) is None
    assert [e.runtime for e in runtime_spare._spares(ro.RUNTIME_OWNERSHIP)] == [rt]
    assert _pid_is_still_held(rt.pid) is True


@pytest.mark.asyncio
async def test_a_dead_spare_is_not_held():
    rt = _Runtime()
    acq = await _placed(rt)
    await ro.RUNTIME_OWNERSHIP.release(acq.lease, keep_spare=True)
    rt.alive = False
    assert _pid_is_still_held(rt.pid) is False


@pytest.mark.asyncio
async def test_the_kill_gate_refuses_a_kept_spare_from_outside_the_table():
    rt = _Runtime()
    acq = await _placed(rt)
    await ro.RUNTIME_OWNERSHIP.release(acq.lease, keep_spare=True)
    assert ro.authorize_runtime_kill(rt.pid, reason="leaked provider teardown", caller="t") is False
    assert ro.authorize_runtime_kill(rt, reason="provider shutdown", caller="t") is False


@pytest.mark.asyncio
async def test_the_idle_timer_ends_the_spare_through_runtime_kill(monkeypatch):
    monkeypatch.setattr(runtime_spare, "SPARE_IDLE_SECS", 0.0)
    rt = _Runtime()
    acq = await _placed(rt)
    await ro.RUNTIME_OWNERSHIP.release(acq.lease, keep_spare=True)

    await finished(rt.killed.wait(), "the spare's idle kill")
    assert rt.kills == [True], "the table's own kill must pass the gate"
    assert ro.RUNTIME_OWNERSHIP._entries == []


@pytest.mark.asyncio
async def test_a_joiner_claims_the_spare_and_holds_it_by_its_lease():
    rt = _Runtime()
    first = await _placed(rt)
    await ro.RUNTIME_OWNERSHIP.release(first.lease, keep_spare=True)
    second = await _placed(rt, "dashboard:chat-2-1")
    assert second.runtime is rt and second.joined
    assert runtime_spare._spares(ro.RUNTIME_OWNERSHIP) == []
    assert _pid_is_still_held(rt.pid) is True
    assert await ro.RUNTIME_OWNERSHIP.release(second.lease) is rt
    assert _pid_is_still_held(rt.pid) is False


# ── The reset and its callers, end to end through SessionManager ──

_KEY = "dashboard:chat-1-1"


def _provider(rt: _Runtime, *, shared: bool, keep_spare: bool) -> AsyncMock:
    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.has_active_turn = lambda: False
    provider.session_activity_at = None
    provider._shared_runtime = shared
    client = MagicMock()
    client._pid = rt.pid
    client._child_pids = {_CHILD: None}
    client._start_time = None
    provider._client = client
    provider.lease = None
    provider.before_release = None

    async def shutdown(*_a: Any, **_k: Any) -> None:
        # ``shutdown_shared``: close, release, and kill what the release hands back.
        if provider.before_release is not None:
            await provider.before_release()
        if provider.lease is not None:
            last = await ro.RUNTIME_OWNERSHIP.release(provider.lease, keep_spare=keep_spare)
            provider.lease = None
            if last is not None:
                await last.kill(expected=True, reason="provider shutdown (last shared session)")

    provider.shutdown.side_effect = shutdown
    return provider


async def _manager(
    rt: _Runtime, *, shared: bool = True, keep_spare: bool = True, cfg: Any = None
) -> SessionManager:
    if cfg is None:
        cfg = KiroCrewConfig()
        cfg.session.timeout_secs = 2
    provider = _provider(rt, shared=shared, keep_spare=keep_spare)
    mgr = SessionManager(cfg, provider_factory=lambda session_key=None, **_k: provider)
    await mgr.get_or_create(_KEY)
    mgr.release(_KEY)
    provider.lease = (await _placed(rt, _KEY)).lease
    return mgr


class _Kills:
    def __init__(self, *runtimes: _Runtime) -> None:
        self.runtimes = runtimes
        self.tree = AsyncMock()
        self.pid = AsyncMock()
        self.sweep = MagicMock()

    def _exists(self, pid: int) -> bool:
        return any(r.pid == pid and r.exists for r in self.runtimes)

    def patches(self) -> Any:
        from contextlib import ExitStack

        stack = ExitStack()
        stack.enter_context(patch("kiro_crew.platform_compat.pid_exists", side_effect=self._exists))
        stack.enter_context(patch("kiro_crew.platform_compat.kill_process_tree_async", self.tree))
        stack.enter_context(patch("kiro_crew.platform_compat.kill_pid_async", self.pid))
        stack.enter_context(patch("kiro_crew.acp.client._get_child_pids", return_value=[]))
        stack.enter_context(patch("kiro_crew.acp.client._kill_escaped_children", self.sweep))
        return stack

    def sigkilled(self, pid: int) -> bool:
        calls = self.tree.await_args_list + self.pid.await_args_list
        return any(c.args[0] == pid for c in calls)


async def _next_turn_runtime(old: _Runtime) -> object:
    """The runtime the chat's next start is placed on."""
    fresh = _Runtime()

    async def spawn() -> _Runtime:
        return fresh

    acq = await ro.RUNTIME_OWNERSHIP.acquire("k", _KEY, spawn, cap=16)
    return acq.runtime


async def _assert_engine_ended(rt: _Runtime, kills: _Kills) -> None:
    assert rt.kills == [True], "the release did not end the engine by its own kill"
    assert not kills.sigkilled(rt.pid), "the reset SIGKILLed the engine"
    assert runtime_spare._spares(ro.RUNTIME_OWNERSHIP) == [], "the engine was kept as a spare"
    assert await _next_turn_runtime(rt) is not rt, "the chat's next turn rejoined the old engine"


@pytest.mark.asyncio
async def test_a_reset_of_the_last_holder_ends_its_engine_and_keeps_no_spare():
    rt = _Runtime()
    mgr = await _manager(rt)
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY) is True
    await _assert_engine_ended(rt, kills)


#: Every keyword shape a caller hands ``reset`` (grep of ``sessions.reset(`` /
#: ``_owner.reset(`` at the time of writing).
_RESET_CALLS = {
    "circuit breaker, chat_runtime_sharing switches, hooks, taskrunner": {},
    "rss recycle and idle-sweep hibernation": {
        "skip_if_busy": True,
        "skip_if_injecting": True,
        "expect_session": "<live>",
    },
    "slot reload and the switch handlers": {"skip_if_busy": False, "forget_unused_start": True},
    "spec repair": {"skip_if_busy": True},
    "spec reproject": {"expect_session": "<live>"},
    "parent end": {"ends_conversation": True},
}


@pytest.mark.parametrize("call", sorted(_RESET_CALLS))
@pytest.mark.asyncio
async def test_every_reset_shape_ends_a_sole_holders_engine(call):
    rt = _Runtime()
    mgr = await _manager(rt)
    kwargs = {
        k: (mgr._sessions[_KEY] if v == "<live>" else v) for k, v in _RESET_CALLS[call].items()
    }
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY, **kwargs) is True
    await _assert_engine_ended(rt, kills)


@pytest.mark.asyncio
async def test_the_circuit_breaker_ends_a_failing_sole_engine():
    rt = _Runtime()
    mgr = await _manager(rt)
    kills = _Kills(rt)
    with kills.patches():
        tripped = False
        for _ in range(_CIRCUIT_BREAKER_THRESHOLD):
            tripped = await mgr.record_failure(_KEY)
            if tripped:
                break
    assert tripped, "the circuit breaker never tripped"
    assert _KEY not in mgr._sessions
    await _assert_engine_ended(rt, kills)


@pytest.mark.asyncio
async def test_the_slot_reload_ends_the_sole_engine():
    from kiro_crew.dashboard.chat_handlers import _reset_slot_session

    rt = _Runtime()
    mgr = await _manager(rt)
    state = MagicMock()
    state.sessions = mgr
    slot = MagicMock()
    slot.key = "chat-1-1"
    kills = _Kills(rt)
    with kills.patches():
        assert await _reset_slot_session(state, slot, _KEY) is True
    await _assert_engine_ended(rt, kills)


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling")
@pytest.mark.asyncio
async def test_the_rss_recycle_of_a_sole_lease_engine_ends_it():
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    cfg.session.watchdog_rss_max_mb = 1000
    rt = _Runtime()
    mgr = await _manager(rt, cfg=cfg)
    mgr._sessions[_KEY].last_used = float("-inf")
    mgr.get_pid = MagicMock(return_value=rt.pid)
    kills = _Kills(rt)
    with (
        kills.patches(),
        patch("kiro_crew.session.platform_compat.IS_WINDOWS", False),
        patch("kiro_crew.session._build_child_map", return_value={}),
        patch("kiro_crew.session._rss_mb_from_tree", return_value=2048),
    ):
        await mgr._rss_threshold_check()
    assert set(mgr._cleanup_boundary().state.rss_recycled) == {_KEY}, "no recycle ran"
    await _assert_engine_ended(rt, kills)


@pytest.mark.asyncio
async def test_the_idle_sweep_hibernation_ends_the_engine_and_keeps_no_spare():
    rt = _Runtime()
    mgr = await _manager(rt)
    async with mgr._lock:
        mgr._sessions[_KEY].last_used = time.monotonic() - 5_000
    kills = _Kills(rt)
    with kills.patches():
        await mgr._expire_idle(timeout_secs=3600)  # flake-ok: the idle timeout judged, not a wait
    assert _KEY not in mgr._sessions, "the sweep did not hibernate the chat"
    await _assert_engine_ended(rt, kills)


# ── What must not change ──


@pytest.mark.asyncio
async def test_a_close_of_the_last_chat_keeps_the_spare():
    rt = _Runtime()
    mgr = await _manager(rt)
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.remove(_KEY) is not False
    assert rt.kills == []
    assert not kills.sigkilled(rt.pid)
    assert [e.runtime for e in runtime_spare._spares(ro.RUNTIME_OWNERSHIP)] == [rt]


@pytest.mark.asyncio
async def test_a_reset_on_an_engine_with_another_holder_leaves_it_alone():
    rt = _Runtime()
    mgr = await _manager(rt)
    other = await _placed(rt, "dashboard:chat-2-1")
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY) is True
    assert rt.kills == [] and rt.alive
    assert not kills.sigkilled(rt.pid)
    kills.sweep.assert_not_called()
    entry = next(e for e in ro.RUNTIME_OWNERSHIP._entries if e.runtime is rt)
    assert not entry.closed, "an engine with another holder was closed to joins"
    await ro.RUNTIME_OWNERSHIP.release(other.lease)


@pytest.mark.asyncio
async def test_the_other_holder_leaving_during_the_reset_leaves_a_spare_not_a_sigkill():
    """The race the survivor check still guards: the reset saw another holder, so it did
    not close the engine; that holder left during the shutdown, so this release was the
    last and kept the spare. The survivor check must read the spare as held."""
    rt = _Runtime()
    mgr = await _manager(rt)
    other = await _placed(rt, "dashboard:chat-2-1")

    async def other_leaves() -> None:
        await ro.RUNTIME_OWNERSHIP.release(other.lease, keep_spare=True)

    mgr._sessions[_KEY].provider.before_release = other_leaves
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY) is True
    assert [e.runtime for e in runtime_spare._spares(ro.RUNTIME_OWNERSHIP)] == [rt]
    assert not kills.sigkilled(rt.pid), "the reset SIGKILLed the spare the race kept"
    kills.sweep.assert_not_called()


@pytest.mark.asyncio
async def test_a_dead_engine_is_still_force_killed_and_swept():
    rt = _Runtime()
    rt.outlives_kill = True  # the runtime is dead, its process is still there
    mgr = await _manager(rt)
    rt.alive = False
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY) is True
    assert kills.sigkilled(rt.pid)
    kills.sweep.assert_called_once()


@pytest.mark.asyncio
async def test_a_runtime_that_is_not_shared_keeps_its_force_kill():
    rt = _Runtime()
    mgr = await _manager(rt, shared=False, keep_spare=False)
    rt.outlives_kill = True
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY) is True
    assert kills.sigkilled(rt.pid)
    kills.sweep.assert_called_once()


@pytest.mark.asyncio
async def test_a_harness_other_than_kas_keeps_no_spare_and_its_force_kill():
    rt = _Runtime(ACP_BACKEND_KIRO)
    rt.outlives_kill = True
    mgr = await _manager(rt)
    kills = _Kills(rt)
    with kills.patches():
        assert await mgr.reset(_KEY) is True
    assert runtime_spare._spares(ro.RUNTIME_OWNERSHIP) == []
    assert kills.sigkilled(rt.pid)
    kills.sweep.assert_called_once()
