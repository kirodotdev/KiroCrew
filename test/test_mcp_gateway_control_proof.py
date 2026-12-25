"""``claim`` and ``abort`` are accepted from the owning gateway or with a valid sender proof.

A local ``kirocrew chat``, ``run`` or ``eval`` is not the daemon's owner but claims
the runtimes it starts. It proves it runs outside every agent sandbox by signing the
frame with a subkey of the token-signing key, which every sandbox tier masks
(``control_proof``). A frame with no proof, or a proof made over another frame, is
refused from any sender that is not the owner.
"""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.mcp_gateway import abort as abort_mod
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import control_proof
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import control
from kiro_crew.testing.ids import unallocatable_pids

OWNER_PID = os.getpid()
STRANGER_PID, RUNTIME_PID = unallocatable_pids(2)
KEY = b"k" * 32


class _Writer:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        self.sent.append(json.loads(data.decode("utf-8")))

    async def drain(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _daemon(_floor_monkeypatch):
    _floor_monkeypatch.setattr(gw, "_OWNER_PID", OWNER_PID)
    _floor_monkeypatch.setattr(gw, "SecurityEventLog", lambda: MagicMock())
    _floor_monkeypatch.setattr(control.socketsec, "PEER_IDENTITY_SUPPORTED", True)
    _floor_monkeypatch.setattr(control.platform_compat, "is_exec_supervisor_of", lambda *_a: False)
    _floor_monkeypatch.setattr(control_proof, "_root_key", lambda: KEY)
    for table in (gw._CONN_INDEX, gw._TOKEN_BINDINGS):
        table.clear()
    yield
    for table in (gw._CONN_INDEX, gw._TOKEN_BINDINGS):
        table.clear()


def _sender(monkeypatch, pid: int | None) -> None:
    monkeypatch.setattr(control.socketsec, "get_peer_pid", lambda _w: pid)


async def _send(frame: dict[str, Any]) -> dict[str, Any]:
    # Over the wire, as the daemon receives it.
    wire = json.loads(json.dumps(frame))
    writer = _Writer()
    assert await control._serve_control_frame(wire, writer, MagicMock(), admission=None)
    (reply,) = writer.sent
    return reply


def _claim() -> dict[str, Any]:
    return claim_mod.build_claim_frame(RUNTIME_PID, "dashboard:chat-1", None, "tok")


def _unsigned(frame: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in frame.items() if k != control_proof.PROOF_FIELD}


# ── the proof itself ──────────────────────────────────────────────


def test_a_built_claim_and_abort_carry_a_proof_that_verifies() -> None:
    assert control_proof.verify(_claim())
    assert control_proof.verify(abort_mod.build_abort_frame([RUNTIME_PID], "stop"))


def test_a_proof_does_not_survive_an_edited_frame() -> None:
    frame = _claim()
    frame["caller"]["session_key"] = "dashboard:someone-else"
    assert not control_proof.verify(frame)


def test_an_abort_frames_session_token_is_inside_its_proof() -> None:
    # The token narrows the abort to the named sessions of a shared process, so the proof must
    # cover it: swapping it or removing it from a signed frame breaks the proof.
    frame = abort_mod.build_abort_frame([RUNTIME_PID], "stop", ("tok-a",))
    assert frame["stub_session_tokens"] == ["tok-a"]
    assert control_proof.verify(frame)
    assert not control_proof.verify({**frame, "stub_session_tokens": ["tok-b"]})
    removed = dict(frame)
    del removed["stub_session_tokens"]
    assert not control_proof.verify(removed)


def test_no_readable_key_means_no_proof(monkeypatch) -> None:
    monkeypatch.setattr(control_proof, "_root_key", lambda: None)
    frame = _claim()
    assert control_proof.PROOF_FIELD not in frame
    assert not control_proof.verify(frame)


# ── claim ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_unproven_claim_from_a_non_owner_binds_nothing(monkeypatch) -> None:
    _sender(monkeypatch, STRANGER_PID)
    reply = await _send(_unsigned(_claim()))
    assert reply["type"] == "claim-rejected"
    assert "sender proof" in reply["reason"]
    assert not gw._TOKEN_BINDINGS


@pytest.mark.asyncio
async def test_a_claim_whose_proof_was_made_for_another_session_binds_nothing(
    monkeypatch,
) -> None:
    _sender(monkeypatch, STRANGER_PID)
    frame = _claim()
    frame["caller"]["session_key"] = "dashboard:someone-else"
    reply = await _send(frame)
    assert reply["type"] == "claim-rejected"
    assert not gw._TOKEN_BINDINGS


@pytest.mark.asyncio
async def test_a_proven_claim_from_a_local_cli_is_applied(monkeypatch) -> None:
    _sender(monkeypatch, STRANGER_PID)
    reply = await _send(_claim())
    assert reply["type"] != "claim-rejected", reply
    assert gw._TOKEN_BINDINGS


@pytest.mark.asyncio
async def test_the_owner_needs_no_proof(monkeypatch) -> None:
    _sender(monkeypatch, OWNER_PID)
    reply = await _send(_unsigned(_claim()))
    assert reply["type"] != "claim-rejected", reply
    assert gw._TOKEN_BINDINGS


# ── abort ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_unproven_abort_from_a_non_owner_is_refused(monkeypatch) -> None:
    _sender(monkeypatch, STRANGER_PID)
    frame = _unsigned(abort_mod.build_abort_frame([RUNTIME_PID], "stop"))
    reply = await _send(frame)
    assert reply["type"] == "abort-rejected"


@pytest.mark.asyncio
async def test_a_proven_abort_from_a_local_cli_is_applied(monkeypatch) -> None:
    _sender(monkeypatch, STRANGER_PID)
    reply = await _send(abort_mod.build_abort_frame([RUNTIME_PID], "stop"))
    assert reply["type"] == "aborted", reply


@pytest.mark.asyncio
async def test_send_abort_sends_a_signed_frame(monkeypatch) -> None:
    seen: list[dict[str, Any]] = []

    class _Conn:
        def write(self, data: bytes) -> None:
            seen.append(json.loads(data))

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    class _Reader:
        async def readline(self) -> bytes:
            return b'{"type": "aborted", "cancelled": 0, "stubs": 0}\n'

    async def _connect(_path: str, **_kw: Any):
        return _Reader(), _Conn()

    monkeypatch.setattr(abort_mod.transport, "connect", _connect)
    await abort_mod._send_abort_inner("s", [RUNTIME_PID], "stop")
    (frame,) = seen
    assert control_proof.verify(frame)


def test_an_abort_frame_carries_the_session_token_and_stays_signed() -> None:
    frame = abort_mod.build_abort_frame([RUNTIME_PID], "stop", ("tok-a", "tok-c"))
    assert frame["stub_session_tokens"] == ["tok-a", "tok-c"]
    assert control_proof.verify(frame)
    assert "stub_session_tokens" not in abort_mod.build_abort_frame([RUNTIME_PID], "stop")
