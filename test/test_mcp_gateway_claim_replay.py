"""The gateway replays its sessions' claims to a daemon that restarted.

gatewayd keeps the token -> session claims in memory only, and refuses a stub
whose token nothing names. A session pushes its claim again at the start of each
turn, so a daemon restart in the middle of a turn left that turn's identity-bound
tools refused until the next one. The gateway remembers the last claim of every
live session and sends them again when a daemon it spawned is serving, next to the
agent bindings it already replays.

The sender is the real one (``claim.send_claim``); only its socket hop is replaced,
by handing the frame to gatewayd's own claim handler.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import mcp_gateway_stub_session_token_helpers
import pytest
from mcp_gateway_stub_session_token_helpers import (
    PARENT_KEY,
    SUB_KEY,
    TOKEN_A,
    TOKEN_B,
    _close,
    _live_conn,
    _next_caller,
)
from test_mcp_gateway_claim import _PID

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.testing.wait import await_until

# Bound by assignment so pytest registers the shared reset for this module.
_clean_gateway_state = mcp_gateway_stub_session_token_helpers._clean_gateway_state

pytestmark = pytest.mark.xdist_group("mcp_gateway")


@pytest.fixture(autouse=True)
def _daemon_in_process(_floor_monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Deliver every claim frame to gatewayd's handler, and record it."""
    delivered: list[dict[str, Any]] = []

    async def _deliver(_socket_path: str, frame: dict[str, Any]) -> bool:
        delivered.append(frame)
        return (await gw._apply_claim(frame))["type"] == "claimed"

    _floor_monkeypatch.setattr(claim_mod, "_send_claim_frame", _deliver)
    # The runtime pids here name no process; each test's sessions are live.
    _floor_monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", lambda _pid: True)
    _floor_monkeypatch.setattr(
        claim_mod.platform_compat, "get_process_start_id", lambda pid: f"start-{pid}"
    )
    # gatewayd's register-time snapshot reads the same process the claim names.
    _floor_monkeypatch.setattr(
        gw,
        "_get_process_start_id",
        lambda pid: claim_mod.platform_compat.get_process_start_id(pid),
    )
    return delivered


@pytest.mark.asyncio
async def test_a_replay_names_every_live_session_to_a_restarted_daemon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two sessions on one runtime, a daemon restart, then the replay alone.

    Their stubs reconnect with the same tokens and are refused. No turn starts,
    so nothing re-pushes a claim: the replay is what gives each its own session.
    """
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    await claim_mod.send_claim("/s", _PID, SUB_KEY, None, TOKEN_B)
    # The restart: a new daemon process starts with an empty table.
    gw._TOKEN_BINDINGS.clear()

    parent_backend, parent_reader, parent_task = await _live_conn(
        monkeypatch, PARENT_KEY, TOKEN_A, "stub-parent"
    )
    sub_backend, sub_reader, sub_task = await _live_conn(
        monkeypatch, PARENT_KEY, TOKEN_B, "stub-sub"
    )
    assert parent_backend.callers[0] is None
    assert sub_backend.callers[0] is None

    assert await claim_mod.replay_claims("/s") == 2

    assert (await _next_caller(parent_backend, parent_reader)).session_key == PARENT_KEY
    assert (await _next_caller(sub_backend, sub_reader)).session_key == SUB_KEY
    await _close(parent_reader, parent_task)
    await _close(sub_reader, sub_task)


@pytest.mark.asyncio
async def test_a_claim_built_with_no_start_token_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch, _daemon_in_process: list[dict[str, Any]]
) -> None:
    """Nothing ties its pid to the claimed runtime, so a recycled pid would inherit it.

    gatewayd takes a missing start token as a match. Replayed, the claim would
    name the session to whatever process holds the pid number now, here a stub
    that reconnects carrying the token. The claim with a start token is still sent.
    """
    monkeypatch.setattr(claim_mod.platform_compat, "get_process_start_id", lambda _pid: None)
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    monkeypatch.setattr(claim_mod.platform_compat, "get_process_start_id", lambda _pid: "gen-1")
    await claim_mod.send_claim("/s", _PID, SUB_KEY, None, TOKEN_B)
    gw._TOKEN_BINDINGS.clear()
    _daemon_in_process.clear()

    recycled_backend, recycled_reader, recycled_task = await _live_conn(
        monkeypatch, PARENT_KEY, TOKEN_A, "stub-recycled"
    )
    sub_backend, sub_reader, sub_task = await _live_conn(
        monkeypatch, PARENT_KEY, TOKEN_B, "stub-sub"
    )

    assert await claim_mod.replay_claims("/s") == 1

    assert [f["stub_session_token"] for f in _daemon_in_process] == [TOKEN_B]
    assert TOKEN_A not in gw._TOKEN_BINDINGS
    assert TOKEN_A not in claim_mod._SENT_CLAIMS
    assert await _next_caller(recycled_backend, recycled_reader) is None
    assert (await _next_caller(sub_backend, sub_reader)).session_key == SUB_KEY
    await _close(recycled_reader, recycled_task)
    await _close(sub_reader, sub_task)


@pytest.mark.asyncio
async def test_a_replay_sends_the_frame_as_it_was_first_built(
    monkeypatch: pytest.MonkeyPatch, _daemon_in_process: list[dict[str, Any]]
) -> None:
    """The runtime's start token is the one read when the claim was made.

    A fresh read after the pid was recycled would name another process.
    """
    monkeypatch.setattr(claim_mod.platform_compat, "get_process_start_id", lambda _pid: "gen-1")
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, "C1", TOKEN_A, "/work/a")
    monkeypatch.setattr(claim_mod.platform_compat, "get_process_start_id", lambda _pid: "gen-2")
    _daemon_in_process.clear()

    assert await claim_mod.replay_claims("/s") == 1

    (frame,) = _daemon_in_process
    assert frame["pid_start_id"] == "gen-1"
    assert frame["stub_session_token"] == TOKEN_A
    assert frame["caller"]["session_key"] == PARENT_KEY
    assert frame["caller"]["channel_id"] == "C1"
    assert frame["work_dir"] == "/work/a"


@pytest.mark.asyncio
async def test_a_replay_sends_only_the_latest_claim_of_a_token(
    _daemon_in_process: list[dict[str, Any]],
) -> None:
    """A token outlives a rekey, and the session that holds it now is the one named."""
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    await claim_mod.send_claim("/s", _PID, "dashboard:chat-2", None, TOKEN_A)
    _daemon_in_process.clear()

    assert await claim_mod.replay_claims("/s") == 1
    assert [f["caller"]["session_key"] for f in _daemon_in_process] == ["dashboard:chat-2"]


class _InlineExecutor(concurrent.futures.Executor):
    """Runs a job in the caller, so a claim reaches its send in a fixed number of loop steps."""

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> concurrent.futures.Future[Any]:
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        future.set_result(fn(*args, **kwargs))
        return future


async def _inline_pool() -> _InlineExecutor:
    return _InlineExecutor()


@pytest.mark.asyncio
async def test_a_rekey_during_the_replay_is_sent_after_the_older_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rekey's claim waits for the replay's frame in flight, then lands last.

    Answered first, it would be overwritten by the older frame, and the daemon
    would name the session that gave the runtime up.
    """
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    monkeypatch.setattr(claim_mod, "warm_claim_pool", _inline_pool)
    deliver = claim_mod._send_claim_frame
    order: list[str] = []
    in_flight, release = asyncio.Event(), asyncio.Event()

    async def _held(socket_path: str, frame: dict[str, Any]) -> bool:
        if not in_flight.is_set():
            in_flight.set()
            await release.wait()
        order.append(frame["caller"]["session_key"])
        return await deliver(socket_path, frame)

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _held)
    replay = asyncio.create_task(claim_mod.replay_claims("/s"))
    tasks: list[asyncio.Task[Any]] = [replay]
    try:
        await await_until(in_flight, what="the replay's first claim entering the sender")
        rekey = asyncio.create_task(
            claim_mod.send_claim("/s", _PID, "dashboard:chat-2", None, TOKEN_A)
        )
        tasks.append(rekey)
        # Far more loop steps than the rekey needs to build its frame and reach the send.
        for _ in range(50):
            await asyncio.sleep(0)
        assert order == [], "the rekey's claim was written while the replay's was in flight"

        release.set()
        await await_until(asyncio.gather(replay, rekey), what="the replay and rekey completing")

        assert order == [PARENT_KEY, "dashboard:chat-2"]
        caller, _pid, _start = gw._TOKEN_BINDINGS[TOKEN_A]
        assert caller.session_key == "dashboard:chat-2"
    finally:
        for task in tasks:
            task.cancel()
        await await_until(
            asyncio.gather(*tasks, return_exceptions=True),
            what="the replay and rekey tasks draining after cancellation",
        )


@pytest.mark.asyncio
async def test_a_rekey_that_gives_up_behind_the_replay_is_what_the_next_replay_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A claim whose budget ends while it waits for a slow daemon is not forgotten.

    The budget ends a claim by cancelling it, which is what this test does, so
    it needs no clock.
    """
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    monkeypatch.setattr(claim_mod, "warm_claim_pool", _inline_pool)
    deliver = claim_mod._send_claim_frame
    in_flight, release = asyncio.Event(), asyncio.Event()

    async def _slow_once(socket_path: str, frame: dict[str, Any]) -> bool:
        if not in_flight.is_set():
            in_flight.set()
            await release.wait()
        return await deliver(socket_path, frame)

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _slow_once)
    replay = asyncio.create_task(claim_mod.replay_claims("/s"))
    tasks: list[asyncio.Task[Any]] = [replay]
    try:
        await await_until(in_flight, what="the replay's first claim entering the sender")
        rekey = asyncio.create_task(
            claim_mod.send_claim("/s", _PID, "dashboard:chat-2", None, TOKEN_A)
        )
        tasks.append(rekey)
        # Far more loop steps than the rekey needs to build its frame and reach the lock.
        for _ in range(50):
            await asyncio.sleep(0)
        rekey.cancel()
        await await_until(
            asyncio.gather(rekey, return_exceptions=True), what="the cancelled rekey completing"
        )
        release.set()
        await await_until(replay, what="the replay completing after the sender is released")
    finally:
        for task in tasks:
            task.cancel()
        await await_until(
            asyncio.gather(*tasks, return_exceptions=True),
            what="the replay and rekey tasks draining after cancellation",
        )

    sent: list[str] = []

    async def _record(socket_path: str, frame: dict[str, Any]) -> bool:
        sent.append(frame["caller"]["session_key"])
        return await deliver(socket_path, frame)

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _record)
    assert await claim_mod.replay_claims("/s") == 1
    assert sent == ["dashboard:chat-2"]


@pytest.mark.asyncio
async def test_an_ended_session_and_a_tokenless_claim_are_not_replayed(
    _daemon_in_process: list[dict[str, Any]],
) -> None:
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    await claim_mod.send_claim("/s", _PID, SUB_KEY, None, TOKEN_B)
    # No token: the claim reaches a whole runtime, which a restarted daemon
    # resolves from the process tree without it.
    await claim_mod.send_claim("/s", _PID, "dashboard:chat-3", None)
    claim_mod.forget_agent_binding(TOKEN_B)
    _daemon_in_process.clear()

    assert await claim_mod.replay_claims("/s") == 1
    assert [f["stub_session_token"] for f in _daemon_in_process] == [TOKEN_A]
    assert await claim_mod.replay_claims(None) == 0


@pytest.mark.asyncio
async def test_a_live_session_claim_survives_the_backstop(
    monkeypatch: pytest.MonkeyPatch, _daemon_in_process: list[dict[str, Any]]
) -> None:
    """Past the cap only a claim whose runtime is gone is dropped, never a live one."""
    live_pid, dead_pid = 1000, 1001
    monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", lambda pid: pid == live_pid)
    monkeypatch.setattr(claim_mod, "MAX_SESSION_BINDINGS", 3)

    await claim_mod.send_claim("/s", live_pid, PARENT_KEY, None, "live-token")
    for i in range(5):
        await claim_mod.send_claim("/s", dead_pid, f"dashboard:gone-{i}", None, f"dead-{i}")

    assert "live-token" in claim_mod._SENT_CLAIMS
    assert len(claim_mod._SENT_CLAIMS) <= 3


@pytest.mark.asyncio
async def test_a_session_whose_runtime_is_gone_is_dropped_not_named(
    monkeypatch: pytest.MonkeyPatch, _daemon_in_process: list[dict[str, Any]]
) -> None:
    """Its pid may be another process by now, and no teardown forgot its claim."""
    live_pid, dead_pid = 1000, 1001
    await claim_mod.send_claim("/s", live_pid, PARENT_KEY, None, TOKEN_A)
    await claim_mod.send_claim("/s", dead_pid, SUB_KEY, None, TOKEN_B)
    monkeypatch.setattr(claim_mod.platform_compat, "pid_exists", lambda pid: pid == live_pid)
    _daemon_in_process.clear()

    assert await claim_mod.replay_claims("/s") == 1
    assert [f["stub_session_token"] for f in _daemon_in_process] == [TOKEN_A]
    assert TOKEN_B not in claim_mod._SENT_CLAIMS


@pytest.mark.asyncio
async def test_a_daemon_that_does_not_answer_ends_the_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One timeout, not one per session: the agent bindings wait behind this replay."""
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    await claim_mod.send_claim("/s", _PID, SUB_KEY, None, TOKEN_B)
    tried: list[str] = []

    async def _silent(_socket_path: str, frame: dict[str, Any]) -> bool:
        tried.append(frame["stub_session_token"])
        raise asyncio.TimeoutError

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _silent)
    assert await claim_mod.replay_claims("/s") == 0
    assert tried == [TOKEN_A]


@pytest.mark.asyncio
async def test_a_send_that_fails_does_not_stop_the_other_sessions_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await claim_mod.send_claim("/s", _PID, PARENT_KEY, None, TOKEN_A)
    await claim_mod.send_claim("/s", _PID, SUB_KEY, None, TOKEN_B)
    sent: list[str] = []

    async def _first_fails(_socket_path: str, frame: dict[str, Any]) -> bool:
        if frame["stub_session_token"] == TOKEN_A:
            raise ConnectionRefusedError("daemon not listening")
        sent.append(frame["stub_session_token"])
        return True

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _first_fails)
    assert await claim_mod.replay_claims("/s") == 1
    assert sent == [TOKEN_B]


@pytest.mark.asyncio
async def test_a_spawned_daemon_gets_the_claims_before_the_agent_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every spawn the manager makes replays both, claims first."""
    from kiro_crew.mcp_gateway import manager as manager_mod

    replayed: list[tuple[str, str]] = []

    async def _claims(socket_path: str, tokens=None, failed=None) -> int:
        replayed.append(("claims", socket_path))
        return 1

    async def _bindings(socket_path: str, tokens=None, failed=None) -> int:
        replayed.append(("bindings", socket_path))
        return 1

    async def _socket_is_up(_path: Path, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(claim_mod, "replay_claims", _claims)
    monkeypatch.setattr(claim_mod, "replay_agent_bindings", _bindings)
    monkeypatch.setattr(claim_mod, "_SENT_CLAIMS", {TOKEN_A: {}})
    mgr = manager_mod.GatewayManager.__new__(manager_mod.GatewayManager)
    mgr._spec = SimpleNamespace(socket_path=Path("/s"))
    monkeypatch.setattr(mgr, "_wait_for_socket", _socket_is_up)

    await mgr._replay_bindings_when_ready()

    assert replayed == [("claims", str(Path("/s"))), ("bindings", str(Path("/s")))]
