"""The gateway's claim and agent-binding replay retries what the daemon did not take.

A daemon that has bound its socket can still refuse or reset frames for a while.
A session whose frame the daemon refused must get it on a later pass, with no
message from its user. These tests drive the real
``GatewayManager._replay_bindings_when_ready`` and the real ``claim.replay_*``
against a scripted daemon side (only the two socket hops are replaced).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import claim_replay
from kiro_crew.mcp_gateway import manager as manager_mod

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_PID_A, _PID_B, _PID_C = 41001, 41002, 41003
_TOKENS = {"tok-a": _PID_A, "tok-b": _PID_B, "tok-c": _PID_C}


class _Daemon:
    """The daemon side of the two socket hops: records frames, refuses on demand."""

    def __init__(self) -> None:
        self.claims: list[str] = []
        self.claim_keys: list[tuple[str, str]] = []  # (token, session key) as delivered
        self.bindings: list[str] = []
        # token -> how many more frames of each kind to refuse; "*" names every token.
        self.refuse_claims: dict[str, int] = {}
        self.refuse_bindings: dict[str, int] = {}
        self.on_refusal: Callable[[str], None] = lambda _token: None

    def _refuse(self, table: dict[str, int], token: str) -> None:
        for key in (token, "*"):
            if table.get(key, 0) > 0:
                table[key] -= 1
                self.on_refusal(token)
                raise ConnectionRefusedError(111, "Connection refused")

    async def claim(self, _socket_path: str, frame: dict[str, Any]) -> bool:
        token = next(t for t, pid in _TOKENS.items() if pid == frame["pid"])
        self._refuse(self.refuse_claims, token)
        self.claims.append(token)
        self.claim_keys.append((token, frame["caller"]["session_key"]))
        return True

    async def binding(self, _socket_path, pid, token, _agents, _start, confined=False) -> bool:
        self._refuse(self.refuse_bindings, token)
        self.bindings.append(token)
        return True


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> _Daemon:
    fake = _Daemon()
    monkeypatch.setattr(claim_mod, "_send_claim_frame", fake.claim)
    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", fake.binding)
    monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", lambda _pid: True)
    monkeypatch.setattr(claim_mod.platform_compat, "get_process_start_id", lambda p: f"gen-{p}")
    for table in (claim_mod._SENT_CLAIMS, claim_mod._BOUND_AGENTS):
        table.clear()
    claim_mod._CONFINED_BINDINGS.clear()
    yield fake
    for table in (claim_mod._SENT_CLAIMS, claim_mod._BOUND_AGENTS):
        table.clear()
    claim_mod._CONFINED_BINDINGS.clear()


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> manager_mod.GatewayManager:
    """A manager whose socket is already up, with backoff shrunk to milliseconds."""
    monkeypatch.setattr(claim_replay, "RETRY_FIRST_SECS", 0.01)  # flake-ok: shrinks the backoff
    monkeypatch.setattr(claim_replay, "RETRY_MAX_SECS", 0.02)  # flake-ok: shrinks the backoff
    mgr = manager_mod.GatewayManager.__new__(manager_mod.GatewayManager)
    mgr._spec = SimpleNamespace(socket_path=Path("/s"))
    mgr._adopted, mgr._watchdog, mgr._telemetry_tasks = True, None, set()

    async def _socket_is_up(_path: Path, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(mgr, "_wait_for_socket", _socket_is_up)
    return mgr


async def _remember_sessions(*tokens: str) -> None:
    """Send each session's claim and binding while no daemon refuses, then forget the sends."""
    for token in tokens:
        pid = _TOKENS[token]
        await claim_mod.send_claim("/s", pid, f"dashboard:{token}", None, token)
        assert await claim_mod.send_agent_binding("/s", pid, token, frozenset({"agent"}))


def _replay_logs(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == claim_replay.logger.name and r.levelno == level and "replay" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_a_refusing_window_heals_without_any_user_action(
    daemon: _Daemon, manager: manager_mod.GatewayManager, caplog: pytest.LogCaptureFixture
) -> None:
    """The daemon has a socket but refuses every frame for a while, then takes them."""
    await _remember_sessions("tok-a", "tok-b", "tok-c")
    daemon.claims.clear()
    daemon.bindings.clear()
    daemon.refuse_claims = {"*": 4}
    daemon.refuse_bindings = {"*": 4}
    caplog.set_level(logging.INFO, logger=claim_replay.logger.name)

    await manager._replay_bindings_when_ready()

    assert sorted(daemon.claims) == ["tok-a", "tok-b", "tok-c"]
    assert sorted(daemon.bindings) == ["tok-a", "tok-b", "tok-c"]
    (line,) = _replay_logs(caplog, logging.INFO)
    assert "replayed 3 claims and 3 agent bindings" in line
    assert _replay_logs(caplog, logging.WARNING) == []


@pytest.mark.asyncio
async def test_a_partial_failure_retries_only_the_tokens_that_failed(
    daemon: _Daemon, manager: manager_mod.GatewayManager
) -> None:
    """Three tenants: one is refused twice. The others are sent once, and not again."""
    await _remember_sessions("tok-a", "tok-b", "tok-c")
    daemon.claims.clear()
    daemon.bindings.clear()
    daemon.refuse_claims = {"tok-b": 2}
    daemon.refuse_bindings = {"tok-b": 2}

    await manager._replay_bindings_when_ready()

    for delivered in (daemon.claims, daemon.bindings):
        assert delivered.count("tok-a") == 1
        assert delivered.count("tok-c") == 1
        assert delivered.count("tok-b") == 1, "delivered once, after two refusals"
        assert delivered[-1] == "tok-b", "it arrived on a retry pass, after the others"


@pytest.mark.asyncio
async def test_a_session_that_appears_while_the_daemon_refuses_is_delivered(
    daemon: _Daemon, manager: manager_mod.GatewayManager
) -> None:
    """A session opened inside the refusing window sent its own frames into the refusal."""
    await _remember_sessions("tok-a")
    daemon.claims.clear()
    daemon.bindings.clear()
    daemon.refuse_claims = {"*": 10_000}
    daemon.refuse_bindings = {"*": 10_000}
    refused = asyncio.Event()
    daemon.on_refusal = lambda _token: refused.set()
    replay = asyncio.ensure_future(manager._replay_bindings_when_ready())

    await asyncio.wait_for(refused.wait(), timeout=30)
    await claim_mod.send_claim("/s", _PID_B, "dashboard:tok-b", None, "tok-b")
    await claim_mod.send_agent_binding("/s", _PID_B, "tok-b", frozenset({"agent"}))
    assert daemon.claims == [] and daemon.bindings == []
    daemon.refuse_claims = {}
    daemon.refuse_bindings = {}
    await asyncio.wait_for(replay, timeout=30)

    assert sorted(daemon.claims) == ["tok-a", "tok-b"]
    assert sorted(daemon.bindings) == ["tok-a", "tok-b"]


@pytest.mark.asyncio
async def test_a_session_closed_meanwhile_is_not_bound_again(
    daemon: _Daemon, manager: manager_mod.GatewayManager
) -> None:
    """The user closes a session while the replay is retrying: its token is never re-sent."""
    await _remember_sessions("tok-a", "tok-b")
    daemon.claims.clear()
    daemon.bindings.clear()
    daemon.refuse_claims = {"*": 1}
    daemon.refuse_bindings = {"*": 1}
    # The first refusal of tok-a is the moment its session ends.
    daemon.on_refusal = lambda token: (
        claim_mod.forget_agent_binding("tok-a") if token == "tok-a" else None
    )

    await manager._replay_bindings_when_ready()

    assert "tok-a" not in daemon.claims
    assert "tok-a" not in daemon.bindings
    assert "tok-b" in daemon.claims
    assert "tok-b" in daemon.bindings


@pytest.mark.asyncio
async def test_a_runtime_that_exited_is_not_sent_a_claim_on_a_retry(
    daemon: _Daemon,
    manager: manager_mod.GatewayManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pid that is gone by the retry (and may be reused) gets no claim, and is not retried."""
    await _remember_sessions("tok-a", "tok-b")
    daemon.claims.clear()
    daemon.refuse_claims = {"*": 1}
    alive = {_PID_A, _PID_B}
    # The runtime of tok-a exits when its first claim is refused.
    daemon.on_refusal = lambda token: alive.discard(_TOKENS[token]) if token == "tok-a" else None
    monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", lambda pid: pid in alive)

    await manager._replay_bindings_when_ready()

    assert daemon.claims == ["tok-b"]
    assert "tok-a" not in claim_mod._SENT_CLAIMS


@pytest.mark.asyncio
async def test_a_retry_carries_the_original_process_generation(
    daemon: _Daemon,
    manager: manager_mod.GatewayManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The retried frames name the runtime as it was, never whoever holds the pid now."""
    await _remember_sessions("tok-a")
    frames: list[Any] = []
    starts: list[Any] = []

    async def _claim(_sock: str, frame: dict[str, Any]) -> bool:
        frames.append(frame.get("pid_start_id"))
        if len(frames) == 1:
            raise ConnectionResetError(104, "Connection reset by peer")
        return True

    async def _binding(_sock, _pid, _tok, _agents, start, confined=False) -> bool:
        starts.append(start)
        return True

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _claim)
    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)
    # The pid is recycled between the failure and the retry.
    monkeypatch.setattr(claim_mod.platform_compat, "get_process_start_id", lambda _p: "gen-new")

    await manager._replay_bindings_when_ready()

    assert frames == [f"gen-{_PID_A}", f"gen-{_PID_A}"]
    assert starts == [f"gen-{_PID_A}"]


@pytest.mark.asyncio
async def test_a_daemon_that_never_accepts_ends_the_replay_with_one_warning(
    daemon: _Daemon,
    manager: manager_mod.GatewayManager,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The retry is bounded in time, and the give-up is one WARNING naming what was left."""
    await _remember_sessions("tok-a", "tok-b")
    daemon.claims.clear()
    daemon.bindings.clear()
    daemon.refuse_claims = {"*": 10_000}
    daemon.refuse_bindings = {"*": 10_000}
    monkeypatch.setattr(claim_replay, "GIVE_UP_SECS", 0.1)  # flake-ok: shrinks the backoff
    caplog.set_level(logging.INFO, logger=claim_replay.logger.name)

    await asyncio.wait_for(manager._replay_bindings_when_ready(), timeout=30)

    (line,) = _replay_logs(caplog, logging.WARNING)
    assert "gave up replaying" in line
    assert "2 claims and 2 agent bindings not delivered" in line
    assert _replay_logs(caplog, logging.INFO) == []
    assert daemon.claims == [] and daemon.bindings == []


@pytest.mark.asyncio
async def test_a_daemon_that_answers_no_is_not_retried(
    daemon: _Daemon, manager: manager_mod.GatewayManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A foreign daemon refuses a non-owner's binding with an answer: that is final."""
    await _remember_sessions("tok-a")
    attempts: list[str] = []

    async def _rejected(_sock, _pid, token, _agents, _start, confined=False) -> bool:
        attempts.append(token)
        return False

    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _rejected)

    await manager._replay_bindings_when_ready()

    assert attempts == ["tok-a"]


@pytest.mark.asyncio
async def test_a_timeout_leaves_the_unsent_claims_for_the_retry(
    daemon: _Daemon, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A daemon that stops answering ends the pass, and the tokens it never reached are failed."""
    await _remember_sessions("tok-a", "tok-b", "tok-c")

    async def _hang(_sock: str, _frame: dict[str, Any]) -> bool:
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _hang)
    monkeypatch.setattr(claim_mod, "_CLAIM_TIMEOUT_SECS", 0.05)  # flake-ok: shrinks the backoff
    failed: set[str] = set()
    caplog.set_level(logging.WARNING)

    assert await claim_mod.replay_claims("/s", failed=failed) == 0
    assert failed == {"tok-a", "tok-b", "tok-c"}
    assert [r for r in caplog.records if "stopped" in r.getMessage()] == []


@pytest.mark.asyncio
async def test_a_claim_rekeyed_while_the_daemon_refuses_is_sent_again(
    daemon: _Daemon, manager: manager_mod.GatewayManager
) -> None:
    """A token the first pass delivered is rekeyed, and the rekey is refused: the retry sends it."""
    await _remember_sessions("tok-a", "tok-b")
    daemon.claims.clear()
    daemon.claim_keys.clear()
    daemon.refuse_claims = {"tok-b": 10_000}
    refused = asyncio.Event()
    daemon.on_refusal = lambda _token: refused.set()
    replay = asyncio.ensure_future(manager._replay_bindings_when_ready())

    await asyncio.wait_for(refused.wait(), timeout=30)
    daemon.refuse_claims["tok-a"] = 1
    await claim_mod.send_claim("/s", _PID_A, "dashboard:rekeyed", None, "tok-a")
    assert ("tok-a", "dashboard:rekeyed") not in daemon.claim_keys
    daemon.refuse_claims = {}
    await asyncio.wait_for(replay, timeout=30)

    assert ("tok-a", "dashboard:rekeyed") in daemon.claim_keys


@pytest.mark.asyncio
async def test_a_connection_closed_before_the_answer_is_a_failure_to_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EOF with no answer is a reset, not a refusal the daemon answered."""

    class _Closed:
        async def readline(self) -> bytes:
            return b""

        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    async def _connect(_path: str) -> tuple[Any, Any]:
        return _Closed(), _Closed()

    monkeypatch.setattr(claim_mod.transport, "connect", _connect)

    with pytest.raises(ConnectionResetError):
        await claim_mod._send_claim_frame("/s", {"pid": 1, "caller": {"session_key": "k"}})
    with pytest.raises(ConnectionResetError):
        await claim_mod._send_agent_binding_inner("/s", 2, "tok", frozenset({"a"}), None)


@pytest.mark.asyncio
async def test_the_last_wait_ends_at_the_deadline_and_gets_a_final_pass(
    daemon: _Daemon, manager: manager_mod.GatewayManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backoff longer than the time left is cut to it, so a daemon ready then is served."""
    await _remember_sessions("tok-a")
    daemon.claims.clear()
    daemon.refuse_claims = {"*": 1}
    monkeypatch.setattr(claim_replay, "RETRY_FIRST_SECS", 0.3)  # flake-ok: shrinks the backoff
    monkeypatch.setattr(claim_replay, "GIVE_UP_SECS", 0.1)  # flake-ok: shrinks the backoff

    await manager._replay_bindings_when_ready()

    assert daemon.claims == ["tok-a"]


@pytest.mark.asyncio
async def test_a_shutdown_cancels_the_replay_still_retrying(
    daemon: _Daemon, manager: manager_mod.GatewayManager
) -> None:
    """A stopped manager must not keep sending to the daemon that replaces its own."""
    await _remember_sessions("tok-a")
    daemon.refuse_claims = {"*": 10_000}
    refused = asyncio.Event()
    daemon.on_refusal = lambda _token: refused.set()
    manager._schedule_binding_replay()
    task = manager._replay_task
    await asyncio.wait_for(refused.wait(), timeout=30)

    await manager._shutdown_locked()

    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


@pytest.mark.asyncio
async def test_a_claim_that_times_out_fails_alone_and_the_others_are_delivered(
    daemon: _Daemon, manager: manager_mod.GatewayManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first cached claim times out twice: the claims after it are delivered, it on its retry."""
    await _remember_sessions("tok-a", "tok-b", "tok-c")
    daemon.claims.clear()
    answer = daemon.claim
    attempts: list[str] = []

    async def _first_times_out_twice(sock: str, frame: dict[str, Any]) -> bool:
        if frame["pid"] == _PID_A:
            attempts.append("tok-a")
            if len(attempts) <= 2:
                raise asyncio.TimeoutError  # the budget ran out; no real wait, no deadline race
        return await answer(sock, frame)

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _first_times_out_twice)

    await manager._replay_bindings_when_ready()

    assert len(attempts) == 3, "the slow claim was retried until it answered"
    assert daemon.claims == ["tok-b", "tok-c", "tok-a"]


@pytest.mark.asyncio
async def test_a_respawn_cancels_the_replay_it_replaces(
    daemon: _Daemon, manager: manager_mod.GatewayManager
) -> None:
    """A second schedule (a watchdog respawn) stops the first replay, so shutdown reaches the only one."""
    await _remember_sessions("tok-a")
    daemon.refuse_claims = {"*": 10_000}
    refused = asyncio.Event()
    daemon.on_refusal = lambda _token: refused.set()
    manager._schedule_binding_replay()
    first = manager._replay_task
    await asyncio.wait_for(refused.wait(), timeout=30)

    manager._schedule_binding_replay()
    second = manager._replay_task
    await asyncio.gather(first, return_exceptions=True)

    assert first is not second
    assert first.cancelled()
    assert not second.done()

    await manager._shutdown_locked()
    await asyncio.gather(second, return_exceptions=True)
    assert second.cancelled()
