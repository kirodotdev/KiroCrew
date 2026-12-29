"""Mutation pins for the MCP gateway spawn path's lines that no test fully held.

These lines on the client side of the MCP gateway -- the manager's daemon argv and
respawn backoff in ``kiro_crew.mcp_gateway.manager``, and the stub's admission
pre-flight, reconnect and fallback exec in ``stub.py``, ``stub_link.py`` and
``stub_fallback.py`` -- carry invariants that no other test fully holds: each mutation
the list below pins leaves green every test that executes its line, every test that
runs the stub or the daemon as a child process and every test that scans their
source. Their silent removal lets a configured ``mcp_gateway.*`` admission value
never reach the daemon, frees a fallback exec's host-budget charge while the exec'd
backend still runs, makes a reconnect skip the spawn queue or give up on a full
daemon, respawns two supervisors in lock-step, or ends a queue-aware wait between two
keepalives or past its budget.

Per pinned line, what no existing test held on the base:

- the daemon argv's admission pairs: the deletion of the ``--spawn-queue-wait-secs``,
  the ``--initialize-timeout-secs``, the three ``--spawn-concurrency*`` and the three
  ``--host-budget-max-*`` pairs (dropping ``--host-memory-mb`` is held by
  ``test_mcp_gateway_manager_coverage.py``; the class covers it too);
- ``_keep_socket_across_exec``'s ``os.set_inheritable``: the deletion (the loosening,
  ``_amain`` closing the socket in place of keeping it, is held by
  ``test_stub_facade.py``);
- ``_reconnect``'s pre-flight: the deletion of each term, ``queue_aware=False`` and
  ``refuse = outcome == _ADMIT_REJECTED``;
- ``_next_respawn_backoff``'s equal jitter: the deletion (``jittered = raw``), and the
  full jitter loosening on every run (``test_recovery_ladder.py``'s sampled-curve test,
  which draws real random numbers, reds it only on some draws);
- ``_SPAWN_QUEUE_SILENCE_SECS = _ENSURE_BACKEND_TIMEOUT_SECS``: the loosening (``= 3.0``);
- ``_ensure_backend_admitted``'s ``timeout=min(silence_secs, remaining)``: the loosening
  (``timeout=silence_secs``).

``AUTOSDE.yaml``'s ``an-invariant-line-needs-a-mutation-pin`` requires each pin to red
under three mutations, not one:

1. the line DELETED,
2. the line LOOSENED to the next-weakest thing a reader might write,
3. the HEALTHY side asserted -- the daemon parses back every configured value, the
   socket is open and inheritable at the exec, a capacity refusal is retried and the
   retry attaches, the delay spans the upper half of the doubled value, and each read
   of a queue-aware wait outlasts the keepalive cadence and ends inside the budget.

Every class below carries all three, or two where one mutation is the only one that
runs: a line whose deletion IS its loosening, the silence constant (deleting it fails
the stub's import) and the read clip (dropping its ``timeout=`` raises on the first
read). Lines whose mutations an existing test already reds are left to that test --
the host-memory sample, the capacity refusal's typed-error service and the configured
initialize bound reaching a backend -- and so are the lines no product caller reaches
or whose change nothing observes. The counts are in the PR description.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest
from test_mcp_gateway_manager_coverage import _spawn_argv
from test_mcp_gateway_stub_admission_fallback import _NullWriter
from test_stub_facade import _Exited, _Run
from test_stub_reconnect_budget import (
    _SERVER_RESULT,
    _CaptureWriter,
    _install_clock,
    _reader_with,
    _run_reconnect,
    _session_with_captured_init,
)

from kiro_crew.mcp_gateway import manager as mgr
from kiro_crew.mcp_gateway import stub, stub_link
from kiro_crew.mcp_gateway.admission import QUEUED_KEEPALIVE_SECS
from kiro_crew.mcp_gateway.daemon import cli as daemon_cli
from kiro_crew.testing.wait import finished

#: The real owners, bound before any test's ``_Run`` replaces them through the facade.
_KEEP_SOCKET_ACROSS_EXEC = stub._keep_socket_across_exec
_SAFE_CLOSE = stub._safe_close

T0 = 1_000.0


# --- the daemon argv ----------------------------------------------------------------

#: A configured ``mcp_gateway.*`` value for every admission flag, none equal to the
#: daemon parser's own default, so a dropped flag shows as the default coming back.
_CONFIGURED = {
    "spawn_concurrency_initial": 3,
    "spawn_concurrency_min": 2,
    "spawn_concurrency_max": 6,
    "spawn_queue_wait_secs": 420,
    "initialize_timeout_secs": 45,
    "host_budget_max_procs": 12,
    "host_budget_max_rss_mb": 3072,
    "host_budget_max_fds": 900,
}


def _daemon_args(argv: list[str]) -> Any:
    """The argv the manager launched, read back by the daemon's own parser."""
    rest = argv[argv.index(mgr._GATEWAYD_MODULE) + 1 :]
    return daemon_cli._build_argparser().parse_args(rest)


class TestEveryConfiguredAdmissionValueReachesTheDaemon:
    """``GatewayManager._spawn_once``'s admission block of the daemon argv: the
    ``--spawn-concurrency`` / ``-min`` / ``-max``, ``--spawn-queue-wait-secs``,
    ``--initialize-timeout-secs``, ``--host-budget-max-procs`` / ``-rss-mb`` / ``-fds``
    and ``--host-memory-mb`` pairs, reached from ``GatewayManager.start``.

    - deleted (each group of pairs dropped): the daemon runs its own parser default
      for that value, and the operator's setting silently never takes effect;
    - healthy: the daemon's parser reads back every configured value.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "expected",
        [
            pytest.param({"host_memory_mb": 2048.0}, id="host-memory-mb"),
            pytest.param({"spawn_queue_wait_secs": 420.0}, id="spawn-queue-wait"),
            pytest.param({"initialize_timeout_secs": 45.0}, id="initialize-timeout"),
            pytest.param(
                {"spawn_concurrency": 3, "spawn_concurrency_min": 2, "spawn_concurrency_max": 6},
                id="spawn-concurrency",
            ),
            pytest.param(
                {
                    "host_budget_max_procs": 12,
                    "host_budget_max_rss_mb": 3072,
                    "host_budget_max_fds": 900,
                },
                id="host-budget",
            ),
        ],
    )
    async def test_the_daemon_parses_back_the_configured_value(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
        short_sock_dir: Any,
        expected: dict[str, Any],
    ) -> None:
        argv, _manager = await _spawn_argv(monkeypatch, tmp_path, short_sock_dir, **_CONFIGURED)
        parsed = _daemon_args(argv)
        assert {dest: getattr(parsed, dest) for dest in expected} == expected


# --- the fallback exec keeps the gateway socket -------------------------------------


class _GatewayLink:
    """The stub's gateway connection as the fallback path sees it: a descriptor the
    exec'd backend would inherit (a pipe end, which every platform can flag), and its
    close."""

    def __init__(self) -> None:
        self._read_end, self._fd = os.pipe()
        self.closed = False

    def fileno(self) -> int:
        return self._fd

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return self if name == "socket" else default

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None

    def release(self) -> None:
        os.close(self._read_end)
        os.close(self._fd)


class TestAQueueAwareFallbackExecInheritsTheGatewaySocket:
    """``_keep_socket_across_exec``'s ``os.set_inheritable(sock.fileno(), True)``, reached
    from ``_amain`` on a fallback-eligible ``ensure_backend`` rejection from a daemon that
    advertised ``spawn_queue``.

    - deleted: the socket closes at the exec, the daemon sees EOF and releases the
      fallback's host-budget charge while the exec'd backend still runs;
    - loosened (``_amain`` closes the socket in place of keeping it): the same;
    - healthy: at the exec the gateway socket is open and inheritable.
    """

    @pytest.mark.asyncio
    async def test_the_socket_is_open_and_inheritable_at_the_exec(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        monkeypatch.delenv("KIROCREW_MCP_LOG", raising=False)
        monkeypatch.delenv("MC_MCP_LOG", raising=False)
        run = _Run(monkeypatch, tmp_path)
        run.registered = {"capabilities": ["poolable_ack", "ensure_backend", "spawn_queue"]}
        run.admission = (stub._ADMIT_REJECTED, {"class": "compat", "reason": "too old"})
        link = _GatewayLink()
        os.set_inheritable(link.fileno(), False)
        at_exec: dict[str, bool] = {}

        async def handshake(_socket_path: str, _payload: dict[str, Any]) -> tuple[Any, ...]:
            return ("reader-1", link, "uuid-1", run.registered)

        def fallback_exec(_args: Any) -> None:
            at_exec["open"] = not link.closed
            at_exec["inheritable"] = os.get_inheritable(link.fileno())
            raise _Exited

        monkeypatch.setattr(stub, "handshake", handshake)
        monkeypatch.setattr(stub, "fallback_exec", fallback_exec)
        monkeypatch.setattr(stub, "_keep_socket_across_exec", _KEEP_SOCKET_ACROSS_EXEC)
        monkeypatch.setattr(stub, "_safe_close", _SAFE_CLOSE)
        try:
            assert await run() == "exec"
        finally:
            link.release()
        assert at_exec == {"open": True, "inheritable": True}


# --- the reconnect's admission pre-flight -------------------------------------------


class TestAReconnectQueuesInTheSpawnGateAndRetriesACapacityRefusal:
    """``_reconnect``'s ``ensure_backend`` pre-flight: ``queue_aware="spawn_queue" in
    _caps`` and ``refuse = outcome == _ADMIT_REJECTED and (cls in _FALLBACK_CLASSES or
    ...)``, reached from ``_amain``'s bridge loop through ``_reconnect_while_draining``.

    - ``queue_aware=False``: a reconnect to a queue-aware daemon gets one silence-window
      read in place of a held place in the spawn gate;
    - ``refuse = outcome == _ADMIT_REJECTED``: a full daemon's ``capacity`` verdict ends
      the session's generation in place of a backoff and a retry;
    - healthy: the pre-flight is queue-aware, a ``capacity`` refusal is retried and the
      second attempt attaches.
    """

    @pytest.mark.asyncio
    async def test_a_capacity_refusal_is_retried_with_a_queue_aware_wait(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_clock(monkeypatch)

        async def handshake(_socket_path: str, _payload: dict[str, Any]) -> tuple[Any, ...]:
            reader = _reader_with({"jsonrpc": "2.0", "id": 7, "result": dict(_SERVER_RESULT)})
            capabilities = ["poolable_ack", "ensure_backend", "spawn_queue"]
            registered = {"type": "registered", "capabilities": capabilities}
            return (reader, _CaptureWriter(), "stub-uuid", registered)

        refusal = {"type": "rejected", "class": "capacity", "reason": "full"}
        verdicts = [(stub._ADMIT_REJECTED, refusal), (stub._ADMIT_READY, {"type": "ready"})]
        queue_aware_seen: list[bool] = []

        async def admitted(*_args: Any, queue_aware: bool, **_kwargs: Any) -> Any:
            queue_aware_seen.append(queue_aware)
            return verdicts.pop(0)

        monkeypatch.setattr(stub, "handshake", handshake)
        monkeypatch.setattr(stub, "_ensure_backend_admitted", admitted)

        assert await _run_reconnect(_session_with_captured_init()) is not None
        assert queue_aware_seen == [True, True]


# --- the supervisor's respawn backoff -----------------------------------------------


class TestTwoSupervisorsRespawnAtDifferentTimes:
    """``GatewayManager._next_respawn_backoff``'s ``jittered = raw / 2.0 + random.random()
    * (raw / 2.0)``, reached from ``_run_watchdog`` after each daemon loss.

    - deleted (``jittered = raw``): every supervisor waits the same doubled delay, so
      two that lost their daemons together respawn in lock-step;
    - loosened (``jittered = random.random() * raw``): a respawn can come almost at
      once in place of after at least half the doubled delay;
    - healthy: the delay spans the upper half of the doubled value with the draw.
    """

    @pytest.mark.parametrize(("draw", "delay"), [(0.0, 8.0), (0.5, 12.0), (1.0, 16.0)])
    def test_the_draw_spreads_the_delay_over_the_upper_half(
        self, monkeypatch: pytest.MonkeyPatch, draw: float, delay: float
    ) -> None:
        monkeypatch.setattr(mgr, "random", SimpleNamespace(random=lambda: draw))
        assert mgr.GatewayManager._next_respawn_backoff(8.0) == delay


# --- the queue-aware admission wait -------------------------------------------------


def _record_read_bounds(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Each bound ``_ensure_backend_admitted`` puts on one read of the daemon's reply."""
    bounds: list[float] = []
    real_wait_for = asyncio.wait_for

    async def wait_for(aw: Any, timeout: Any) -> Any:
        if getattr(getattr(aw, "cr_code", None), "co_name", "") == "_read_frame":
            bounds.append(timeout)
        return await real_wait_for(aw, timeout)

    monkeypatch.setattr(stub_link.asyncio, "wait_for", wait_for)
    return bounds


def _daemon_replies(*lines: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for line in lines:
        reader.feed_data(line)
    reader.feed_eof()
    return reader


class TestAQueueAwareWaitOutlastsTheGapBetweenTwoKeepalives:
    """``_SPAWN_QUEUE_SILENCE_SECS = _ENSURE_BACKEND_TIMEOUT_SECS``, the default every
    product wait uses (no caller passes ``silence_secs``), reached from ``_amain``'s
    pre-flight.

    - loosened (``= 3.0``, under ``admission.QUEUED_KEEPALIVE_SECS``): a stub waiting in
      the daemon's spawn gate times out between two ``queued`` keepalives and falls back
      to a direct exec on a host the daemon is about to refuse;
    - healthy: every read of a queue-aware wait outlasts the keepalive cadence.
    """

    @pytest.mark.asyncio
    async def test_each_read_outlasts_the_keepalive_cadence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bounds = _record_read_bounds(monkeypatch)
        budget = stub._SPAWN_QUEUE_WAIT_BUDGET_SECS
        reader = _daemon_replies(
            b'{"type":"queued","position":1,"capacity":4}\n', b'{"type":"ready"}\n'
        )
        outcome, _frame = await finished(
            stub._ensure_backend_admitted(
                reader,
                _NullWriter(),  # type: ignore[arg-type]
                queue_aware=True,
                total_budget_secs=budget,  # flake-ok: the shipped budget; the reply is already fed
            ),
            "the queue-aware admission wait",
        )
        assert outcome == stub._ADMIT_READY
        assert len(bounds) == 2
        assert all(bound > QUEUED_KEEPALIVE_SECS for bound in bounds)


class TestAQueueAwareReadIsClippedToTheBudgetLeft:
    """``_ensure_backend_admitted``'s ``timeout=min(silence_secs, remaining)``, reached
    from ``_amain``'s pre-flight and ``_reconnect``'s.

    - loosened (``timeout=silence_secs``): the last read of a wait can overrun its total
      budget by up to one silence window, past the point the daemon's refusal is due;
    - healthy: with half a second of the budget left, the read is bounded by it.
    """

    @pytest.mark.asyncio
    async def test_the_last_read_is_bounded_by_the_remaining_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bounds = _record_read_bounds(monkeypatch)
        budget = stub._SPAWN_QUEUE_WAIT_BUDGET_SECS
        late = T0 + budget - 0.5
        readings = iter([T0])
        outcome, _frame = await finished(
            stub._ensure_backend_admitted(
                _daemon_replies(b'{"type":"ready"}\n'),
                _NullWriter(),  # type: ignore[arg-type]
                queue_aware=True,
                total_budget_secs=budget,  # flake-ok: the shipped budget; the reply is already fed
                now=lambda: next(readings, late),
            ),
            "the queue-aware admission wait",
        )
        assert outcome == stub._ADMIT_READY
        assert bounds == [0.5]
