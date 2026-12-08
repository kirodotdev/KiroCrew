"""One MCP server's own failures do not shrink the spawn gate every server uses.

Two shapes of "one server" are pinned here, each through the daemon's real spawn
path (``gatewayd._acquire_backend`` -> ``SpawnGate`` -> ``AdaptivePolicy``):

* a server that starts and ANSWERS ``initialize`` with a JSON-RPC error (an app
  server whose upstream sign-in expired) settles ``refused``, which is no gate
  failure at all, however many chats start it;
* a server whose starts really fail, started from chats with different env and
  work dirs, is many pools but one server, so it does not span the two servers
  the gate signal needs.

Two different servers failing in the same window still cut the gate.
"""

from __future__ import annotations

import asyncio
import errno
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.adaptive.policy import AdaptivePolicy, PolicyParams
from kiro_crew.adaptive.signals import SIGNAL_GATE_FAILURES, Sample, SpawnGateStats
from kiro_crew.mcp_gateway import admission as adm
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import host_budget as hb
from kiro_crew.mcp_gateway.backend import Backend
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until

#: The JSON-RPC error an app server answers ``initialize`` with once the web
#: sign-in its proxy forwards through has expired.
_SIGN_IN_EXPIRED = {"code": -32001, "message": "proxy HTTP 307 Temporary Redirect"}

#: Chats that start the same server, each with its own env and work dir.
_CHATS = 4


def _register(server: str, chat: int) -> dict[str, Any]:
    return {
        "server_name": server,
        "command_args_hash": f"{server}-cmd".ljust(16, "0"),
        "effective_env_hash": f"env{chat}".ljust(16, "0"),
        "work_dir": f"/work/chat-{chat}",
        "binary_version": "1.0",
        "os_uid": 1000,
    }


def _key(server: str, chat: int) -> PoolKey:
    return PoolKey.from_register(_register(server, chat))


def _resolver(pool_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
    return "server-bin", [], {}, pool_key.work_dir


async def _noop_pump() -> None:
    return None


def _live_backend(pool_key: PoolKey) -> tuple[Backend, asyncio.Event]:
    """A backend whose process stays up until the returned event is set."""
    proc = MagicMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    exited = asyncio.Event()
    proc.wait = exited.wait
    stdin = MagicMock()
    stdin.drain = AsyncMock()
    now = time.monotonic()
    backend = Backend(
        pool_key=pool_key,
        process=proc,
        stdin=stdin,
        stdout=MagicMock(),
        created_at=now,
        last_used_at=now,
    )
    backend.run_stdout_pump = _noop_pump  # type: ignore[method-assign]
    return backend, exited


def _admission(clock: list[float]) -> adm.Admission:
    return adm.Admission(
        gate=adm.SpawnGate(4, clock=lambda: clock[0]),
        budget=hb.HostBudget(hb.HostBudgetLimits(max_procs=0)),
        initialize_timeout_secs=10.0,  # flake-ok: the watcher's window, never waited out
        spawn_queue_wait_secs=30.0,
    )


@pytest.fixture(autouse=True)
def _daemon_seams(_floor_monkeypatch):
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()
    _floor_monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
    _floor_monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
    yield
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()


class _GateCut:
    """The adaptive policy reading the gate's snapshot on the gate's own clock."""

    def __init__(self, gate: adm.SpawnGate, clock: list[float]) -> None:
        self._gate = gate
        self._clock = clock
        self._policy = AdaptivePolicy(PolicyParams(exec_ceiling=10, exec_initial=4))
        self.observe()

    def observe(self) -> tuple[int, frozenset[str]]:
        stats = SpawnGateStats.from_snapshot(self._gate.snapshot())
        decision = self._policy.observe(
            Sample(t=self._clock[0], loop_lag_ms=10.0, free_mem_mb=16_000.0, spawn_gate=stats)
        )
        return decision.spawn_gate_capacity, decision.signals


class TestOneServerIsNotTheHost:
    @pytest.mark.asyncio
    async def test_a_server_answering_an_initialize_error_in_every_chat_cuts_nothing(
        self, monkeypatch
    ) -> None:
        clock = [1000.0]
        admission = _admission(clock)
        pool = BackendPool(max_backends=8)
        cut = _GateCut(admission.gate, clock)
        spawned: list[tuple[Backend, asyncio.Event]] = []

        async def spawn(**kwargs: Any) -> Backend:
            spawned.append(_live_backend(kwargs["pool_key"]))
            return spawned[-1][0]

        monkeypatch.setattr(gw, "spawn_backend", spawn)
        for chat in range(_CHATS):
            clock[0] += 1.0
            await gw._acquire_backend(
                pool, _key("app-server", chat), _resolver, admission=admission
            )
            backend, exited = spawned[-1]
            backend._init_state = "in_flight"
            await backend._on_upstream_initialize(
                {"jsonrpc": "2.0", "id": "gw-1", "error": _SIGN_IN_EXPIRED}
            )
            exited.set()
            await async_wait_until(
                lambda: admission.gate.in_flight == 0, describe=lambda: "the permit is released"
            )

        capacity, signals = cut.observe()
        assert SIGNAL_GATE_FAILURES not in signals
        assert capacity == 4
        outcomes = admission.gate.snapshot()["outcomes"]
        assert outcomes["failure"] == 0, "an answered error is not a failed start"
        assert outcomes["refused"] == _CHATS
        await admission.close()

    @pytest.mark.asyncio
    async def test_one_server_failing_from_chats_with_different_env_and_ws_is_one_server(
        self, monkeypatch
    ) -> None:
        clock = [1000.0]
        admission = _admission(clock)
        pool = BackendPool(max_backends=8)
        cut = _GateCut(admission.gate, clock)
        monkeypatch.setattr(
            gw, "spawn_backend", AsyncMock(side_effect=OSError(errno.ENOENT, "missing binary"))
        )
        for chat in range(_CHATS):
            clock[0] += 1.0
            with pytest.raises(OSError):
                await gw._acquire_backend(
                    pool, _key("broken-server", chat), _resolver, admission=admission
                )

        capacity, signals = cut.observe()
        assert SIGNAL_GATE_FAILURES not in signals
        assert capacity == 4
        snap = admission.gate.snapshot()
        assert snap["outcomes"]["failure"] == _CHATS
        assert snap["failing_pools"] == _CHATS, "each chat's env and work dir is its own pool"
        assert snap["failing_servers"] == 1
        await admission.close()

    @pytest.mark.asyncio
    async def test_two_different_servers_failing_to_start_still_cut_the_gate(
        self, monkeypatch
    ) -> None:
        clock = [1000.0]
        admission = _admission(clock)
        pool = BackendPool(max_backends=8)
        cut = _GateCut(admission.gate, clock)
        monkeypatch.setattr(
            gw, "spawn_backend", AsyncMock(side_effect=OSError(errno.ENOENT, "missing binary"))
        )
        for server in ("first-server", "second-server"):
            clock[0] += 1.0
            with pytest.raises(OSError):
                await gw._acquire_backend(pool, _key(server, 0), _resolver, admission=admission)

        capacity, signals = cut.observe()
        assert SIGNAL_GATE_FAILURES in signals
        assert capacity < 4
        assert admission.gate.snapshot()["failing_servers"] == 2
        await admission.close()


class TestRefusedVersusFailedInitialize:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "refused,outcome",
        # The wire strings the stats frame carries, so the cases collect on any build.
        [(True, "refused"), (False, "failure")],
    )
    async def test_only_an_answered_error_settles_refused(self, refused, outcome) -> None:
        gate = adm.SpawnGate(1)
        permit = await gate.acquire(label="p", server="s")
        done = asyncio.Event()
        done.set()
        await gate.watch_initialize(
            permit,
            init_done=done,
            init_state=lambda: "failed",
            init_refused=lambda: refused,
            process_exited=AsyncMock(),
            timeout=5.0,  # flake-ok: the watcher's own window, never waited on
        )
        assert permit.outcome == outcome and permit.released
        assert gate.snapshot()["outcomes"][outcome] == 1

    @pytest.mark.asyncio
    async def test_a_malformed_initialize_result_is_an_answer_too(self) -> None:
        backend, _exited = _live_backend(_key("app-server", 0))
        backend._init_state = "in_flight"
        await backend._on_upstream_initialize({"jsonrpc": "2.0", "id": "gw-1", "result": "x"})
        assert backend._init_state == "failed" and backend._init_refused is True

    @pytest.mark.asyncio
    async def test_a_backend_that_dies_during_initialize_is_not_refused(self) -> None:
        backend, _exited = _live_backend(_key("app-server", 0))
        backend._init_state = "in_flight"
        backend.shutdown = AsyncMock()  # type: ignore[method-assign]
        await backend._init_deadline(0)
        assert backend._init_state == "failed" and backend._init_refused is False
