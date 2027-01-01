"""``manager_http_regrant``: the HTTP re-grant, the restart replay's lanes and the spawn seam.

- On, a pong from another daemon re-grants with the manager's socket and that pid;
  a failed re-grant is logged and left for the next pong. Off, nothing is asked.
- Off, a replay whose claims fail is logged, never raised (main's replay).
- On, a session whose claim a call may read is granted again right behind that claim,
  however many claims of other sessions are still to go; no claim is sent twice.
- On, the first claim or binding the daemon does not take hands the rest to main's
  passes (``claim_replay``); one it all takes is told in one line.
- On, a fault in the claims' lane ends it (no binding is sent) while the re-grant lane
  still runs, and each lane's fault is logged, never raised.
- On, the spawn takes the front's argv and fds and records the daemon's pid; off,
  ``([], ())`` and no record.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.mcp_gateway import claim as _claim
from kiro_crew.mcp_gateway import claim_replay, http_listener, http_session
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


@pytest.fixture
def front_session(runtime_fabric_on, monkeypatch) -> None:
    """One session on the HTTP front of the daemon that serves."""
    record = http_session._Granted(str(_SOCK), {}, 0, UNALLOCATABLE_PID)
    monkeypatch.setattr(http_session, "_GRANTED", {"on the front": record})
    monkeypatch.setattr(http_listener, "serving_daemon", lambda path: UNALLOCATABLE_PID)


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

    async def claims_fail(path, **_k):
        raise OSError("refused")

    async def bindings(path, **_k):
        bound.append(path)

    monkeypatch.setattr(_claim, "replay_claims", claims_fail)
    monkeypatch.setattr(_claim, "replay_agent_bindings", bindings)
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.mcp_gateway.manager"):
        asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    assert bound == []
    assert "mcp-gateway: claim and agent-binding replay failed" in caplog.messages


def test_on_failed_first_claims_end_their_lane_and_the_re_grant_still_runs(
    front_session, monkeypatch, caplog
) -> None:
    bound: list[str] = []
    regranted: list[str] = []

    async def claims_fail(path, tokens, failed):
        raise OSError("refused")

    async def bindings(path, tokens, failed):
        bound.append(path)

    async def fake_regrant(path, pid, **_kwargs):
        regranted.append(path)
        raise RuntimeError("no grant")

    monkeypatch.setattr(_claim, "_SENT_CLAIMS", {"ta": {}})
    monkeypatch.setattr(_claim, "replay_claims", claims_fail)
    monkeypatch.setattr(_claim, "replay_agent_bindings", bindings)
    monkeypatch.setattr(http_session, "regrant_after_restart", fake_regrant)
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

    async def record(path, *a, **_k):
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

    async def replay_claims(path, tokens, failed):
        events.append(("claims", frozenset(tokens)))
        return len(tokens)

    async def replay_bindings(path, tokens, failed):
        events.append(("bindings", None))
        return 0

    async def fake_regrant(path, pid, before):
        events.append(("regrant", None))

    monkeypatch.setattr(_claim, "_SENT_CLAIMS", sent)
    monkeypatch.setattr(_claim, "replay_claims", replay_claims)
    monkeypatch.setattr(_claim, "replay_agent_bindings", replay_bindings)
    monkeypatch.setattr(http_session, "claim_may_wait", lambda token: token in waiting)
    monkeypatch.setattr(http_session, "regrant_after_restart", fake_regrant)
    asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    return events


def test_on_the_claims_a_call_may_wait_on_go_first_and_the_rest_after(
    front_session, monkeypatch
) -> None:
    # tw: a call may wait on it. tc: it may too, but it is confined, so it goes with
    # the rest. tr: nothing waits on it.
    sent = {"tw": {"confined": False}, "tc": {"confined": True}, "tr": {}}
    events = _claims_staged(monkeypatch, sent, waiting={"tw", "tc"})

    claims = [e for e in events if e[0] == "claims"]
    assert [tokens for _, tokens in claims] == [{"tc"}, {"tr"}, {"tw"}]
    replayed = [t for _, tokens in claims for t in tokens]
    assert sorted(replayed) == sorted(sent), "a claim was dropped or sent twice"
    assert events.index(claims[-1]) < events.index(
        ("bindings", None)
    ), "bindings before waiting claims"
    assert ("regrant", None) in events


def test_on_with_nothing_to_wait_on_each_claim_goes_once(front_session, monkeypatch) -> None:
    sent = {"ta": {}, "tb": {"confined": True}}
    events = _claims_staged(monkeypatch, sent, waiting=set())

    assert [e for e in events if e[0] == "claims"] == [
        ("claims", {"ta"}),
        ("claims", {"tb"}),
    ]
    assert ("bindings", None) in events


def test_on_a_re_grant_waits_for_its_own_claim_and_no_other(front_session, monkeypatch) -> None:
    events: list[str] = []
    others = [f"t{n}" for n in range(50)]
    may_wait = {"lean"}

    async def replay_claims(path, tokens, failed):
        await asyncio.sleep(0)
        events.extend(f"claim {token}" for token in tokens)
        return len(tokens)

    async def fake_regrant(path, pid, before):
        for token in ("lean", "own"):
            await before(token)
            events.append(f"grant {token}")

    async def bindings(path, tokens, failed):
        events.append("bindings")
        return 0

    monkeypatch.setattr(_claim, "_SENT_CLAIMS", {t: {} for t in [*others, "own", "lean"]})
    monkeypatch.setattr(_claim, "replay_claims", replay_claims)
    monkeypatch.setattr(_claim, "replay_agent_bindings", bindings)
    monkeypatch.setattr(http_session, "claim_may_wait", lambda token: token in may_wait)
    monkeypatch.setattr(http_session, "regrant_after_restart", fake_regrant)
    asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    assert events[0] == "grant lean", "a session whose claim may wait waited for a claim"
    assert events.index("claim own") < events.index("grant own") < events.index("claim t49")
    assert len(events) == len(set(events)), "a claim was sent twice"
    assert events[-1] == "bindings"


@pytest.mark.parametrize("refused", ["tb", "tw", "a binding"])
def test_on_the_first_frame_not_taken_hands_the_rest_to_main_s_passes(
    front_session, monkeypatch, refused
) -> None:
    events: list[str] = []

    async def claims(path, tokens, failed):
        events.extend(sorted(tokens))
        failed.update({refused} & tokens)
        return len(tokens - {refused})

    async def bindings(path, tokens, failed):
        events.append("bindings")
        if refused == "a binding":
            failed.add("ta")
        return 0

    async def until_delivered(path):
        events.append("main's passes")

    async def fake_regrant(path, pid, before):
        pass

    monkeypatch.setattr(_claim, "_SENT_CLAIMS", {t: {} for t in ("ta", "tb", "tc", "tw")})
    monkeypatch.setattr(_claim, "replay_claims", claims)
    monkeypatch.setattr(_claim, "replay_agent_bindings", bindings)
    monkeypatch.setattr(claim_replay, "until_delivered", until_delivered)
    monkeypatch.setattr(http_session, "claim_may_wait", lambda token: token == "tw")
    monkeypatch.setattr(http_session, "regrant_after_restart", fake_regrant)
    asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    sent = {
        "tb": ["ta", "tb"],
        "tw": ["ta", "tb", "tc", "tw"],
        "a binding": ["ta", "tb", "tc", "tw", "bindings"],
    }
    assert events == [*sent[refused], "main's passes"]


def test_on_a_replay_the_daemon_took_says_so_once(front_session, monkeypatch, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="kiro_crew.mcp_gateway.manager"):
        _claims_staged(monkeypatch, {"ta": {}, "tb": {}, "tw": {}}, waiting={"tw"})
    assert caplog.messages == [f"mcp-gateway: replayed 3 claims and 0 agent bindings to {_SOCK}"]


def test_on_with_no_session_on_the_front_the_replay_is_main_s(front_session, monkeypatch) -> None:
    passes: list[str] = []

    async def until_delivered(path):
        passes.append(path)

    monkeypatch.setattr(http_session, "_GRANTED", {})
    monkeypatch.setattr(claim_replay, "until_delivered", until_delivered)
    assert _claims_staged(monkeypatch, {"ta": {}, "tb": {}}, waiting=set()) == [("regrant", None)]
    assert passes == [str(_SOCK)]


def test_on_a_switch_that_flipped_off_since_the_caller_read_it_replays_nothing(
    monkeypatch,
) -> None:
    """``replay_bindings_when_ready`` read the switch on; ``_replay_on`` reads it again
    and a flip to off sends nothing."""
    reads = iter([True, False])
    monkeypatch.setattr(regrant, "runtime_fabric_on", lambda: next(reads))
    sent: list[str] = []

    async def record(path, *a, **_k):
        sent.append(path)

    monkeypatch.setattr(_claim, "replay_claims", record)
    monkeypatch.setattr(_claim, "replay_agent_bindings", record)
    monkeypatch.setattr(http_session, "regrant_after_restart", record)
    asyncio.run(regrant.replay_bindings_when_ready(_manager()))
    assert sent == []
