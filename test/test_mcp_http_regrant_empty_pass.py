"""A re-grant pass that grants nothing still tells the daemon the pass is over.

A restarted daemon holds the requests of tokens it does not know until the gateway's
first pass ends (``http_front._authorized_or_held``). When every record is dropped (its
engine gone), the pass grants nothing, and the end marker is what lets the daemon judge
those held requests at once instead of at the window's end.
"""

from __future__ import annotations

import os
from test.mcp_http_front_helpers import hold, release

import pytest

from kiro_crew.mcp_gateway import http_listener, http_session

ME = os.getpid()
SOCK = "/sock-empty-pass"
GONE_PID = 2**22 + 12345  # past Linux pid_max (2**22): never a live process


@pytest.mark.asyncio
async def test_a_pass_that_drops_every_record_still_sends_its_end(monkeypatch):
    hold(SOCK, daemon_pid=ME)
    try:
        port = http_listener.held_port(SOCK)
        frame = {"token": "g" * 64, "pid": GONE_PID, "caller": {"session_key": "s"}}
        granted = {"stub-gone": http_session._Granted(SOCK, frame, port, 1)}
        monkeypatch.setattr(http_session, "_GRANTED", granted)
        monkeypatch.setattr(http_session, "_PASS_TOLD", {})
        sent: list[dict] = []

        async def _ask(_path: str, frame: dict) -> dict:
            sent.append(frame)
            return {"type": "http-regrant-done"}

        async def _grant(*_a: object) -> tuple:
            raise AssertionError("a dropped record is never granted again")

        monkeypatch.setattr(http_session, "_ask", _ask)
        monkeypatch.setattr(http_session, "_grant", _grant)
        assert await http_session.regrant_after_restart(SOCK, ME) == 0
        assert granted == {}
        assert sent == [{"type": "http_grant", "regrant_done": True}]
        assert http_session._PASS_TOLD == {SOCK: ME}
    finally:
        release()
