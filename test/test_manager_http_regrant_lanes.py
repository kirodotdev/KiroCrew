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
from kiro_crew.testing.ids import UNALLOCATABLE_PID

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
    regrant.note_spawned(str(_SOCK), SimpleNamespace(pid=UNALLOCATABLE_PID))
    assert noted == [(str(_SOCK), UNALLOCATABLE_PID)]


def test_off_the_spawn_is_main_s_and_records_nothing(monkeypatch) -> None:
    _off(monkeypatch)
    noted: list[object] = []
    monkeypatch.setattr(http_listener, "note_spawned", lambda path, pid: noted.append(pid))

    assert regrant.spawn_args(str(_SOCK)) == ([], ())
    regrant.note_spawned(str(_SOCK), SimpleNamespace(pid=UNALLOCATABLE_PID))
    assert noted == []


def test_on_a_daemon_that_never_serves_gets_no_replay(runtime_fabric_on, monkeypatch) -> None:
    sent: list[str] = []

    async def record(path, *a):
        sent.append(path)

    monkeypatch.setattr(_claim, "replay_claims", record)
    monkeypatch.setattr(_claim, "replay_agent_bindings", record)
    asyncio.run(regrant.replay_bindings_when_ready(_manager(ready=False)))
    assert sent == []


def _claims_staged(monkeypatch, sent: dict, waiting: set[str]) -> list[tuple[str, object]]:
    """Run the on replay over *sent* claims; the events it made, in order.

    ``waiting`` are the tokens a held call may wait on (``claim_may_wait``).
    """
    events: list[tuple[str, object]] = []

    async def replay_claims(path, tokens=None):
        events.append(("claims", frozenset(tokens)))

    async def replay_bindings(path):
        events.append(("bindings", None))

    async def fake_regrant(path, pid):
        events.append(("regrant", None))

    monkeypatch.setattr(_claim, "_SENT_CLAIMS", sent)
    monkeypatch.setattr(_claim, "replay_claims", replay_claims)
    monkeypatch.setattr(_claim, "replay_agent_bindings", replay_bindings)
    monkeypatch.setattr(http_session, "claim_may_wait", lambda token: token in waiting)
    monkeypatch.setattr(http_session, "regrant_after_restart", fake_regrant)
    monkeypatch.setattr(http_listener, "serving_daemon", lambda path: None)
    asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    return events


def test_on_the_claims_a_call_may_wait_on_go_first_and_whole_the_rest_after(
    runtime_fabric_on, monkeypatch
) -> None:
    # tw: a call may wait on it. tc: it may too, but it is confined, so it goes with
    # the rest. tr: nothing waits on it.
    sent = {"tw": {"confined": False}, "tc": {"confined": True}, "tr": {}}
    events = _claims_staged(monkeypatch, sent, waiting={"tw", "tc"})

    claims = [e for e in events if e[0] == "claims"]
    assert claims[0] == ("claims", frozenset({"tc", "tr"})), "the first lane is the non-waiting"
    assert claims[1] == ("claims", frozenset({"tw"})), "the waiting claim is replayed whole, second"
    assert len(claims) == 2, "a claim was replayed twice or an empty set was sent"
    replayed = [t for _, tokens in claims for t in tokens]
    assert sorted(replayed) == sorted(sent), "a claim was dropped or sent twice"
    assert events.index(claims[1]) < events.index(
        ("bindings", None)
    ), "bindings before waiting claims"
    assert ("regrant", None) in events


def test_on_with_nothing_to_wait_on_all_claims_go_in_the_first_lane_only(
    runtime_fabric_on, monkeypatch
) -> None:
    sent = {"ta": {}, "tb": {"confined": True}}
    events = _claims_staged(monkeypatch, sent, waiting=set())

    assert [e for e in events if e[0] == "claims"] == [("claims", frozenset({"ta", "tb"}))]
    assert ("bindings", None) in events


def test_on_a_switch_that_flipped_off_since_the_caller_read_it_replays_nothing(
    monkeypatch,
) -> None:
    """``replay_bindings_when_ready`` read the switch on; ``_replay_on`` reads it again
    and a flip to off sends nothing (it does not even wait for the socket)."""
    reads = iter([True, False])
    monkeypatch.setattr(regrant, "runtime_fabric_on", lambda: next(reads))
    sent: list[str] = []
    waited: list[str] = []

    async def record(path, *a):
        sent.append(path)

    async def wait_for_socket(path, timeout):
        waited.append(path)
        return True

    mgr = _manager()
    mgr._wait_for_socket = wait_for_socket
    monkeypatch.setattr(_claim, "replay_claims", record)
    monkeypatch.setattr(_claim, "replay_agent_bindings", record)
    monkeypatch.setattr(http_session, "regrant_after_restart", record)
    asyncio.run(regrant.replay_bindings_when_ready(mgr))
    assert sent == [] and waited == []
