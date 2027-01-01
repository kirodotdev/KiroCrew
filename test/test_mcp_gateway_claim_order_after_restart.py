"""After a gatewayd restart, a claim a call may read lands before its session's grant.

A restarted daemon learns from a session's claim alone the token binding a stub's
identity rests on, the session's confinement, and the folder a third-party server's
paths are scoped to. So a session that may need its claim is granted again only behind
it, and no session's re-grant waits for another's claim. Only a session the gateway knows needs none waits:
a live front grant, no stub kept, every served server Kiro Crew's own control plane
(which takes its caller from the grant), and not confined
(``http_session.claim_may_wait``). Its claim goes beside the re-grants.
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

from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import http_listener, http_session
from kiro_crew.mcp_gateway import manager as manager_mod

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
#: Spelled as the manager reads its socket path (``str(Path)``), so the held listener's
#: key is the one the restart looks up on every host.
SOCK = str(Path("/sock-claim-order"))
LEAN = 2000
NEEDED = {
    "pooled-third-party": "granted, serves a server that is not Crew's",
    "kept-a-stub": "granted, kept one stub",
    "confined": "granted, its claim says confined",
    "no-grant": "no grant at all",
}


def _record(may_wait: bool, key: str) -> http_session._Granted:
    frame = {"pid": ME, "token": "t" * 64, "caller": {"session_key": key, "origin": ""}}
    granted = http_session._Granted(SOCK, frame, 40000, 1)
    granted.claim_may_wait = may_wait
    return granted


@pytest.fixture
def restart(monkeypatch):
    """LEAN lean sessions, then the NEEDED ones, created last; every send logged in order."""
    hold(SOCK, daemon_pid=ME)
    port = http_listener.held_port(SOCK)
    claims: dict[str, dict] = OrderedDict()
    granted: dict[str, Any] = {}
    # Each built claim carries its runtime's start token; replay drops one without it.
    for n in range(LEAN):
        claims[f"lean-{n}"] = {
            "pid": ME,
            "pid_start_id": f"start-{n}",
            "caller": {"session_key": f"lean-{n}"},
        }
        granted[f"lean-{n}"] = _record(True, f"lean-{n}")
    for token in NEEDED:
        claims[token] = {
            "pid": ME,
            "pid_start_id": f"start-{token}",
            "caller": {"session_key": token},
            "work_dir": f"/w/{token}",
        }
    claims["confined"]["confined"] = True
    granted["confined"] = _record(True, "confined")
    granted["pooled-third-party"] = _record(False, "pooled-third-party")
    granted["kept-a-stub"] = _record(False, "kept-a-stub")
    for record in granted.values():
        record.port = port
    monkeypatch.setattr(claim_mod, "_SENT_CLAIMS", claims)
    # The binding carries its claim's token; replay names no agents for one without it.
    binding = (ME, claims["lean-0"]["pid_start_id"], frozenset({"a"}))
    monkeypatch.setattr(claim_mod, "_BOUND_AGENTS", {"lean-0": binding})
    monkeypatch.setattr(http_session, "_GRANTED", granted)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    log: list[tuple[str, str]] = []

    async def _claim(_path: str, frame: dict) -> bool:
        await asyncio.sleep(0)
        log.append(("claim", frame["caller"]["session_key"]))
        return True

    async def _grant(_path: str, frame: dict) -> tuple:
        await asyncio.sleep(0)
        log.append(("grant", frame["caller"]["session_key"]))
        return port, ME, [], []

    async def _binding(*_a: Any, **_k: Any) -> bool:
        log.append(("binding", ""))
        return True

    async def _ask(_path: str, _frame: dict) -> dict:
        return {"type": "http-regrant-done"}

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _claim)
    monkeypatch.setattr(claim_mod, "_send_agent_binding_inner", _binding)
    monkeypatch.setattr(http_session, "_grant", _grant)
    monkeypatch.setattr(http_session, "_ask", _ask)
    mgr = manager_mod.GatewayManager.__new__(manager_mod.GatewayManager)
    mgr._spec = SimpleNamespace(socket_path=Path(SOCK))

    async def _socket_is_up(_path: Path, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(mgr, "_wait_for_socket", _socket_is_up)
    yield mgr, log
    release()


@pytest.mark.asyncio
async def test_every_needed_claim_lands_before_its_own_sessions_grant(restart):
    mgr, log = restart
    await mgr._replay_bindings_when_ready()
    for token in NEEDED:
        assert log.count(("claim", token)) == 1
        if token != "no-grant":
            assert log.index(("claim", token)) < log.index(("grant", token))
    assert sum(1 for kind, _ in log if kind == "grant") == LEAN + 3


@pytest.mark.asyncio
async def test_a_lean_sessions_grant_does_not_wait_for_its_claim(restart):
    mgr, log = restart
    await mgr._replay_bindings_when_ready()
    first_grant = [kind for kind, _ in log].index("grant")
    lean_claims = [
        i for i, (kind, key) in enumerate(log) if kind == "claim" and key.startswith("lean")
    ]
    assert len(lean_claims) == LEAN, "every lean claim is still replayed"
    assert lean_claims[-1] > first_grant, "the lean claims run beside the re-grants"
    binding = log.index(("binding", ""))
    assert binding > lean_claims[-1], "the bindings still follow every claim"


def _stub(name: str, **env: str) -> dict:
    args = ["-m", STUB_MODULE, "--server", name, "--agent", "kirocrew"]
    pairs = [{"name": k, "value": v} for k, v in env.items()]
    return {"name": name, "command": "/usr/bin/python3", "args": args, "env": pairs}


CREW = [_stub("kirocrew-core"), _stub("kirocrew-cron")]


@pytest.mark.parametrize(
    ("entries", "served", "confined", "may_wait"),
    [
        (CREW, ["kirocrew-core", "kirocrew-cron"], False, True),
        (CREW, ["kirocrew-core"], False, False),
        ([CREW[0], _stub("github")], ["kirocrew-core", "github"], False, False),
        ([CREW[0], _stub("git", KIROCREW_MCP_PER_CHAT="1")], ["kirocrew-core"], False, False),
        (CREW, ["kirocrew-core", "kirocrew-cron"], True, False),
    ],
    ids=["lean", "one-stub-kept", "a-third-party-server", "a-per-chat-stub", "confined"],
)
@pytest.mark.asyncio
async def test_a_start_records_whether_its_claim_may_wait(
    monkeypatch, entries, served, confined, may_wait
):
    hold(SOCK, daemon_pid=ME)
    try:
        port = http_listener.held_port(SOCK)
        monkeypatch.setattr(http_session, "_GRANTED", {})

        async def _grant(_path: str, frame: dict) -> tuple:
            return port, ME, [n for n in served if n in frame["servers"]], []

        monkeypatch.setattr(http_session, "_grant", _grant)
        await http_session.serve_over_http(
            SOCK, ME, "dashboard:chat-x", "stub-x", entries, confined=confined
        )
        assert http_session.claim_may_wait("stub-x") is may_wait
    finally:
        release()


def test_a_claim_with_no_grant_record_does_not_wait(monkeypatch):
    monkeypatch.setattr(http_session, "_GRANTED", {})
    assert http_session.claim_may_wait("stub-x") is False
    assert http_session.claim_may_wait("") is False
