"""``stand-down`` and ``set-spawn-capacity`` are accepted only from the owning gateway.

Every connection passes the same-uid peer gate, which any process of the same
user also passes, so that gate does not say who sent a frame. These two frames,
which only the owning gateway sends, run the owner check that ``agent-binding``
and ``owner-port`` already run.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.daemon import control
from kiro_crew.testing.ids import unallocatable_pids

OWNER_PID = os.getpid()
(STRANGER_PID,) = unallocatable_pids(1)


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
    for table in (gw._CONN_INDEX, gw._TOKEN_BINDINGS):
        table.clear()
    yield
    for table in (gw._CONN_INDEX, gw._TOKEN_BINDINGS):
        table.clear()


def _sender(monkeypatch, pid: int | None) -> None:
    monkeypatch.setattr(control.socketsec, "get_peer_pid", lambda _w: pid)


async def _send(
    frame: dict[str, Any], *, stop: asyncio.Event | None = None, admission: Any = None
) -> dict[str, Any]:
    writer = _Writer()
    handled = await control._serve_control_frame(
        frame, writer, MagicMock(), stop_event=stop, admission=admission
    )
    assert handled is True
    assert len(writer.sent) == 1
    return writer.sent[0]


# ── stand-down ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_stand_down_from_a_non_owner_is_refused_and_the_daemon_keeps_running(
    monkeypatch,
) -> None:
    _sender(monkeypatch, STRANGER_PID)
    stop = asyncio.Event()
    # ``stale_code`` is a ground that needs no stem list: without the owner
    # check this frame ends the daemon.
    reply = await _send({"type": "stand-down", "caller_fingerprint": "not-this-code"}, stop=stop)
    assert reply["type"] == "stand-down-rejected"
    assert "owner" in reply["reason"]
    assert not stop.is_set()


@pytest.mark.asyncio
async def test_stand_down_from_the_owner_is_still_honoured(monkeypatch) -> None:
    _sender(monkeypatch, OWNER_PID)
    stop = asyncio.Event()
    reply = await _send({"type": "stand-down", "caller_fingerprint": "not-this-code"}, stop=stop)
    assert reply["type"] == "standing-down"
    assert stop.is_set()


@pytest.mark.asyncio
async def test_stand_down_is_refused_when_the_sender_cannot_be_identified(monkeypatch) -> None:
    _sender(monkeypatch, None)
    stop = asyncio.Event()
    reply = await _send({"type": "stand-down", "caller_fingerprint": "not-this-code"}, stop=stop)
    assert reply["type"] == "stand-down-rejected"
    assert not stop.is_set()


@pytest.mark.asyncio
async def test_a_replacement_may_ask_a_daemon_whose_owner_has_exited_to_yield(
    monkeypatch,
) -> None:
    monkeypatch.setattr(gw, "_OWNER_PID", 2_000_001)
    monkeypatch.setattr(gw, "_pid_exists", lambda pid: pid != 2_000_001)
    _sender(monkeypatch, STRANGER_PID)
    stop = asyncio.Event()
    reply = await _send({"type": "stand-down", "orphaned": True}, stop=stop)
    assert reply["type"] == "standing-down", reply
    assert stop.is_set()


# ── set-spawn-capacity ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_set_spawn_capacity_from_a_non_owner_is_refused_and_audited(monkeypatch) -> None:
    sink = MagicMock()
    monkeypatch.setattr(gw, "SecurityEventLog", lambda: sink)
    _sender(monkeypatch, STRANGER_PID)
    reply = await _send({"type": "set-spawn-capacity", "capacity": 1})
    assert reply["type"] == "spawn-capacity-rejected"
    (row,) = [
        e.kwargs
        for e in sink.log_api_access.call_args_list
        if e.kwargs.get("operation") == "mcp-gateway.set_spawn_capacity"
    ]
    assert row["outcome"] == "denied"


def _capacity_rows(sink: MagicMock) -> list[dict[str, Any]]:
    return [
        e.kwargs
        for e in sink.log_api_access.call_args_list
        if e.kwargs.get("operation") == "mcp-gateway.set_spawn_capacity"
    ]


@pytest.mark.asyncio
async def test_set_spawn_capacity_from_the_owner_is_audited_with_sender_and_capacity(
    monkeypatch,
) -> None:
    sink = MagicMock()
    monkeypatch.setattr(gw, "SecurityEventLog", lambda: sink)
    _sender(monkeypatch, OWNER_PID)
    admission = MagicMock()
    admission.gate.set_capacity.return_value = 3
    admission.gate.snapshot.return_value = {}
    reply = await _send({"type": "set-spawn-capacity", "capacity": 3}, admission=admission)
    assert reply["type"] == "spawn-capacity"
    (row,) = _capacity_rows(sink)
    assert row["outcome"] == "allowed"
    assert row["caller"] == f"pid:{OWNER_PID}"
    assert row["error"] == "capacity=3"


@pytest.mark.asyncio
async def test_set_spawn_capacity_with_an_unusable_value_is_audited_as_denied(
    monkeypatch,
) -> None:
    sink = MagicMock()
    monkeypatch.setattr(gw, "SecurityEventLog", lambda: sink)
    _sender(monkeypatch, OWNER_PID)
    reply = await _send({"type": "set-spawn-capacity", "capacity": "x"}, admission=MagicMock())
    assert reply["type"] == "spawn-capacity-rejected"
    (row,) = _capacity_rows(sink)
    assert row["outcome"] == "denied"
    assert "invalid capacity" in row["error"]


# ── where no sender can be attested ───────────────────────────────


@pytest.mark.asyncio
async def test_a_daemon_with_no_owner_keeps_the_same_uid_socket_gate(monkeypatch) -> None:
    monkeypatch.setattr(gw, "_OWNER_PID", 0)
    _sender(monkeypatch, STRANGER_PID)
    stop = asyncio.Event()
    reply = await _send({"type": "stand-down", "caller_fingerprint": "not-this-code"}, stop=stop)
    assert reply["type"] == "standing-down"
