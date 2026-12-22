"""After a gatewayd restart the re-grant pass and the claim replay run side by side.

The HTTP front's re-grants and the stubs' claims are separate passes over every live
session: a stub is refused identity until a claim names its token, and a front
request is held only while re-grants keep landing. Neither pass waits out the other's
whole pass, claims still go before bindings, and one pass failing does not stop the
other. The daemon side is faked at its send helpers; each re-grant answers on its own
loop turn, as a socket round trip does.
"""

from __future__ import annotations

import asyncio
import os
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_http_front_helpers import hold, release

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import http_listener, http_session
from kiro_crew.mcp_gateway import manager as manager_mod

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
#: Spelled as the manager reads its socket path (``str(Path)``), so the held listener's
#: key is the one the restart looks up on every host.
SOCK = str(Path("/sock-side-by-side"))
SESSIONS = 2000
STUB_TOKEN = "stub-of-another-harness"


@pytest.fixture
def restart(monkeypatch):
    """A restarted daemon on a held listener, *SESSIONS* front grants to send again,
    one stub session's claim and agent binding; every send recorded in ``log``."""
    hold(SOCK, daemon_pid=ME)
    port = http_listener.held_port(SOCK)
    granted: dict[str, Any] = OrderedDict()
    for n in range(SESSIONS):
        origin = "person" if n % 25 == 7 else ""
        frame = {
            "token": f"{n:064d}",
            "pid": ME,
            "caller": {"session_key": f"s{n}", "origin": origin},
        }
        granted[f"front-{n}"] = http_session._Granted(SOCK, frame, port, 1)
    monkeypatch.setattr(http_session, "_GRANTED", granted)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    log: dict[str, list] = {"grants": [], "claims": [], "bindings": [], "marker": []}

    async def _grant(_path: str, frame: dict) -> tuple[int, int, list, list]:
        await asyncio.sleep(0)
        log["grants"].append(frame["caller"]["origin"])
        return port, ME, [], []

    async def _ask(_path: str, frame: dict) -> dict:
        if frame.get("handshakes"):  # asked once the pass is over (``keep_handshakes``)
            return {"type": "http-handshakes", "handshakes": []}
        log["marker"].append((frame.get("regrant_done"), len(log["grants"])))
        return {"type": "http-regrant-done"}

    async def _claim(_path: str, frame: dict) -> bool:
        log["claims"].append(len(log["grants"]))
        return True

    async def _binding(*_a: Any, **_k: Any) -> bool:
        log["bindings"].append(len(log["claims"]))
        return True

    # A built claim carries its runtime's start token; replay drops one without it.
    claim_frame = {
        "type": "claim",
        "pid": ME,
        "pid_start_id": "start-stub",
        "caller": {"session_key": "stub-chat"},
    }
    monkeypatch.setattr(claim_mod, "_SENT_CLAIMS", OrderedDict({STUB_TOKEN: claim_frame}))
    # The binding carries the same token; replay names no agents for one without it.
    binding = (ME, claim_frame["pid_start_id"], frozenset({"a"}))
    monkeypatch.setattr(claim_mod, "_BOUND_AGENTS", {STUB_TOKEN: binding})
    monkeypatch.setattr(http_session, "_grant", _grant)
    monkeypatch.setattr(http_session, "_ask", _ask)
    monkeypatch.setattr(claim_mod, "_send_claim_frame", _claim)
    monkeypatch.setattr(claim_mod, "send_agent_binding", _binding)
    mgr = manager_mod.GatewayManager.__new__(manager_mod.GatewayManager)
    mgr._spec = SimpleNamespace(socket_path=Path(SOCK))

    async def _socket_is_up(_path: Path, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(mgr, "_wait_for_socket", _socket_is_up)
    yield mgr, log
    release()


@pytest.mark.asyncio
async def test_a_stub_sessions_claim_lands_while_re_grants_are_still_pending(restart):
    mgr, log = restart
    await mgr._replay_bindings_when_ready()
    assert len(log["claims"]) == 1 and log["claims"][0] < SESSIONS
    assert log["bindings"] == [1]
    # Every front session is still re-granted, persons first.
    persons = sum(1 for n in range(SESSIONS) if n % 25 == 7)
    assert len(log["grants"]) == SESSIONS
    assert log["grants"][:persons] == ["person"] * persons


@pytest.mark.asyncio
async def test_a_failing_re_grant_pass_does_not_stop_the_claims(restart, monkeypatch):
    mgr, log = restart

    async def _raises(*_a: Any, **_k: Any) -> int:
        raise RuntimeError("re-grant pass failed")

    monkeypatch.setattr(http_session, "regrant_after_restart", _raises)
    await mgr._replay_bindings_when_ready()
    assert log["claims"] == [0]
    assert log["bindings"] == [1]


@pytest.mark.asyncio
async def test_a_failing_claim_replay_does_not_stop_the_re_grants(restart, monkeypatch):
    mgr, log = restart

    async def _raises(*_a: Any) -> int:
        raise RuntimeError("claim replay failed")

    monkeypatch.setattr(claim_mod, "replay_claims", _raises)
    await mgr._replay_bindings_when_ready()
    assert len(log["grants"]) == SESSIONS
    assert log["bindings"] == []


@pytest.mark.asyncio
async def test_the_pass_end_is_sent_after_the_last_re_grant_and_only_one_pass_runs(
    restart, monkeypatch
):
    mgr, log = restart
    passes: list[int] = []
    real = http_session.regrant_after_restart

    async def _counted(path: str, daemon_pid: Any, **kwargs: Any) -> int:
        passes.append(daemon_pid)
        return await real(path, daemon_pid, **kwargs)

    monkeypatch.setattr(http_session, "regrant_after_restart", _counted)
    await mgr._replay_bindings_when_ready()
    assert passes == [ME]
    assert log["marker"] == [(True, SESSIONS)]


@pytest.mark.asyncio
async def test_a_claim_replay_that_times_out_ends_only_its_own_lane(restart, monkeypatch):
    mgr, log = restart

    async def _late(_path: str, _frame: dict) -> bool:
        raise asyncio.TimeoutError

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _late)
    await mgr._replay_bindings_when_ready()
    assert len(log["grants"]) == SESSIONS
    assert log["bindings"] == [0], "the bindings still follow the claims that stopped"


@pytest.mark.asyncio
async def test_a_re_grant_pass_that_stops_at_its_first_failure_leaves_the_claims(
    restart, monkeypatch
):
    mgr, log = restart

    async def _refused(_path: str, _frame: dict) -> tuple:
        raise OSError("daemon gone")

    monkeypatch.setattr(http_session, "_grant", _refused)
    await mgr._replay_bindings_when_ready()
    assert log["grants"] == [] and log["marker"] == []
    assert log["claims"] == [0] and log["bindings"] == [1]
