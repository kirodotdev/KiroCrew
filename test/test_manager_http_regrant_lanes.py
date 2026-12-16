"""``manager_http_regrant``: the HTTP re-grant, the restart replay's lanes and the spawn seam.

- On, a pong from another daemon re-grants with the manager's socket and that pid;
  a failed re-grant is logged and left for the next pong. Off, nothing is asked.
- Off, a replay whose claims fail is logged, never raised (main's replay).
- On, a failure of the first claims ends the claims-then-bindings lane (no
  binding is sent) while the re-grant lane still runs, and each lane's failure is
  logged, never raised.
- On, the spawn takes the front's argv and fds and records the daemon's pid; off,
  ``([], ())`` and no record.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

from kiro_crew.mcp_gateway import claim as _claim
from kiro_crew.mcp_gateway import http_listener, http_session
from kiro_crew.mcp_gateway import manager_http_regrant as regrant

_SOCK = Path("/run/kc-test/gatewayd.sock")


def _manager(ready: bool = True) -> SimpleNamespace:
    async def wait_for_socket(path, timeout):
        return ready

    return SimpleNamespace(
        _spec=SimpleNamespace(socket_path=_SOCK), _wait_for_socket=wait_for_socket
    )


def _off(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def test_on_a_pong_re_grants_with_the_socket_and_the_pid(runtime_fabric_on, monkeypatch) -> None:
    asked: list[tuple[str, object]] = []

    async def fake(path, pid):
        asked.append((path, pid))

    monkeypatch.setattr(http_session, "regrant_after_restart", fake)
    asyncio.run(regrant.reconcile_http_grants(_manager(), {"pid": 4321}))
    assert asked == [(str(_SOCK), 4321)]


def test_on_a_failed_re_grant_is_logged_not_raised(runtime_fabric_on, monkeypatch, caplog) -> None:
    async def boom(path, pid):
        raise OSError("socket gone")

    monkeypatch.setattr(http_session, "regrant_after_restart", boom)
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.mcp_gateway.manager"):
        asyncio.run(regrant.reconcile_http_grants(_manager(), {"pid": 1}))
    assert "mcp-gateway: http MCP re-grant failed" in caplog.messages


def test_off_a_pong_asks_no_re_grant(monkeypatch) -> None:
    _off(monkeypatch)
    asked: list[object] = []

    async def fake(path, pid):
        asked.append(pid)

    monkeypatch.setattr(http_session, "regrant_after_restart", fake)
    asyncio.run(regrant.reconcile_http_grants(_manager(), {"pid": 1}))
    assert asked == []


def test_off_a_replay_whose_claims_fail_is_logged_and_sends_no_binding(monkeypatch, caplog) -> None:
    _off(monkeypatch)
    bound: list[str] = []

    async def claims_fail(path, *tokens):
        raise OSError("refused")

    async def bindings(path):
        bound.append(path)

    monkeypatch.setattr(_claim, "replay_claims", claims_fail)
    monkeypatch.setattr(_claim, "replay_agent_bindings", bindings)
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.mcp_gateway.manager"):
        asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    assert bound == []
    assert "mcp-gateway: claim and agent-binding replay failed" in caplog.messages


def test_on_failed_first_claims_end_their_lane_and_the_re_grant_still_runs(
    runtime_fabric_on, monkeypatch, caplog
) -> None:
    bound: list[str] = []
    regranted: list[str] = []

    async def claims_fail(path, tokens):
        raise OSError("refused")

    async def bindings(path):
        bound.append(path)

    async def fake_regrant(path, pid):
        regranted.append(path)
        raise RuntimeError("no grant")

    monkeypatch.setattr(_claim, "_SENT_CLAIMS", {})
    monkeypatch.setattr(_claim, "replay_claims", claims_fail)
    monkeypatch.setattr(_claim, "replay_agent_bindings", bindings)
    monkeypatch.setattr(http_session, "regrant_after_restart", fake_regrant)
    monkeypatch.setattr(http_listener, "serving_daemon", lambda path: None)
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.mcp_gateway.manager"):
        asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    assert regranted == [str(_SOCK)]
    assert bound == [], "a binding was sent after the first claims failed"
    assert caplog.messages.count("mcp-gateway: restart replay failed") == 2


def test_on_a_replay_that_raises_outside_its_lanes_is_logged(
    runtime_fabric_on, monkeypatch, caplog
) -> None:
    async def wait_fails(path, timeout):
        raise OSError("no socket dir")

    mgr = _manager()
    mgr._wait_for_socket = wait_fails
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.mcp_gateway.manager"):
        asyncio.run(regrant.replay_bindings_when_ready(mgr))
    assert "mcp-gateway: claim and agent-binding replay failed" in caplog.messages


def test_on_the_spawn_takes_the_front_s_argv_and_records_the_pid(
    runtime_fabric_on, monkeypatch
) -> None:
    noted: list[tuple[str, int]] = []
    monkeypatch.setattr(http_listener, "spawn_args", lambda path: (["--http-front-fd", "7"], (7,)))
    monkeypatch.setattr(http_listener, "note_spawned", lambda path, pid: noted.append((path, pid)))

    assert regrant.spawn_args(str(_SOCK)) == (["--http-front-fd", "7"], (7,))
    regrant.note_spawned(str(_SOCK), SimpleNamespace(pid=555))
    assert noted == [(str(_SOCK), 555)]


def test_off_the_spawn_is_main_s_and_records_nothing(monkeypatch) -> None:
    _off(monkeypatch)
    noted: list[object] = []
    monkeypatch.setattr(http_listener, "note_spawned", lambda path, pid: noted.append(pid))

    assert regrant.spawn_args(str(_SOCK)) == ([], ())
    regrant.note_spawned(str(_SOCK), SimpleNamespace(pid=555))
    assert noted == []


def test_on_a_daemon_that_never_serves_gets_no_replay(runtime_fabric_on, monkeypatch) -> None:
    sent: list[str] = []

    async def record(path, *a):
        sent.append(path)

    monkeypatch.setattr(_claim, "replay_claims", record)
    monkeypatch.setattr(_claim, "replay_agent_bindings", record)
    asyncio.run(regrant.replay_bindings_when_ready(_manager(ready=False)))
    assert sent == []
