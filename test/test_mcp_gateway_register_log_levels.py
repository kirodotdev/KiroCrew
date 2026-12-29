"""The level of the lines a stub's Register writes to mcp-gatewayd.stdout.

gatewayd logs at INFO by default (``MC_GATEWAYD_LOG``), and its stdout is only
size-checked when a daemon spawns, so a line written for every stub grows the
file for as long as the daemon runs. Every accepted Register is already one
``mcp-gateway.connect`` row in the security event log. So the handshake lines of
a stub the daemon names are DEBUG, and a Register it could not name keeps its
INFO line.

Drives the real ``gatewayd._handle_connection`` loop with the claim suite's fake
backend and security event log.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from test_mcp_gateway_claim import (
    _CALL,
    _claim,
    _handle,
    _patch_env,
    _QueueReader,
    _RecordingWriter,
    _register,
)

from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import socketsec
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_OWN = "dashboard:chat-own-1"
_TOKEN = "t" * 64
_HOST_CHAIN = [9100, 9050, 9020]

#: Each handshake line, by a substring only that line carries.
_LINES = {
    "registered": "registered stub_uuid=cp-stub-0001 ",
    "token-resolved": "resolved to the session its entry names",
    "peer-resolved": "peer-resolved session_key for stub",
    "deferred": "identity deferred to claim-push",
}


@pytest.fixture(autouse=True)
def _clean_state() -> Any:
    gw._CONN_INDEX.clear()
    gw._TOKEN_BINDINGS.clear()
    yield
    gw._CONN_INDEX.clear()
    gw._TOKEN_BINDINGS.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token", "claimed", "walk_key", "debug", "info", "sel_caller"),
    [
        # The launch path: the gateway's claim binds the token before the stub registers.
        (_TOKEN, True, "", {"registered", "token-resolved"}, set(), _OWN),
        # No token, and gatewayd's own peer walk names the session.
        ("", False, _OWN, {"registered"}, {"peer-resolved"}, _OWN),
        # A token no claim has named yet: identity waits for claim-push.
        (_TOKEN, False, "", set(), {"registered", "deferred"}, "unknown"),
        # No token and nothing names the stub.
        ("", False, "", set(), {"registered"}, "unknown"),
    ],
    ids=["claimed-token", "peer-walk", "unclaimed-token", "nameless"],
)
async def test_register_lines_and_levels(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    token: str,
    claimed: bool,
    walk_key: str,
    debug: set[str],
    info: set[str],
    sel_caller: str,
) -> None:
    backend, sel = _patch_env(monkeypatch)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda _w: _HOST_CHAIN[0])
    monkeypatch.setattr(gw, "_resolve_peer_identity", lambda _pid: (walk_key, list(_HOST_CHAIN)))
    if claimed:
        claim = _claim(_HOST_CHAIN[-1], _OWN)
        claim["stub_session_token"] = token
        await gw._apply_claim(claim)
    frame = _register("")
    if token:
        frame["stub_session_token"] = token

    reader = _QueueReader()
    reader.feed(frame)
    reader.feed(_CALL)
    with caplog.at_level(logging.DEBUG, logger=gw.logger.name):
        task = asyncio.create_task(_handle(reader, _RecordingWriter()))
        await async_wait_until(lambda: len(backend.callers) >= 1)
        reader.feed({"type": "unregister"})
        await task

    levels: dict[str, set[int]] = {name: set() for name in _LINES}
    for record in caplog.records:
        if record.name != gw.logger.name:
            continue
        for name, marker in _LINES.items():
            if marker in record.getMessage():
                levels[name].add(record.levelno)
    assert {n for n, lv in levels.items() if lv == {logging.DEBUG}} == debug
    assert {n for n, lv in levels.items() if lv == {logging.INFO}} == info
    assert {n for n, lv in levels.items() if lv} == debug | info

    # What an operator keeps at any level: one audited accept per Register.
    connects = [e for e in sel if e.get("operation") == "mcp-gateway.connect"]
    assert [(e["outcome"], e["caller"]) for e in connects] == [("allowed", sel_caller)]
