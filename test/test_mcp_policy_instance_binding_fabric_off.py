"""Main's announce-on-start pin from ``test_mcp_policy_instance_binding.py``, off.

The test asserts main's start path: a pong without the fabric's field reads as fit
only with the runtime fabric off, so it sets the switch off itself. It lives here
because main's file has no room under the 2,000-line cap for that line.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_mcp_policy_instance_binding import (  # noqa: F401 - the autouse fixture by name
    OWNER_PORT,
    _acks,
    _manager,
    _sent_announce,
    owner_port_state,
)

from kiro_crew import code_fingerprint as cf


@pytest.mark.asyncio
@pytest.mark.parametrize("adopt", [True, False], ids=["adoption", "spawn"])
async def test_a_start_announces_the_stored_port(short_sock_dir, monkeypatch, adopt):
    """Re-announced after the election either way: an adopted daemon holds its
    previous owner's port, and a spawn's argv cannot replace an announce the
    adopted daemon never got."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    m = _manager(short_sock_dir)
    m.set_owner_port(OWNER_PORT)
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(m, "_control_roundtrip", _acks(sent))
    fit = {"type": "pong", "targets": [], "fingerprint": cf.code_fingerprint(), "owner_pid": 0}
    monkeypatch.setattr(m, "_ping_payload", AsyncMock(return_value=fit if adopt else None))

    class _Proc:
        pid = 12345
        returncode = None

    async def spawn() -> dict[str, Any]:
        m._process = _Proc()  # type: ignore[assignment]
        return {**fit, "owner_pid": os.getpid()}

    monkeypatch.setattr(m, "_spawn_and_confirm", spawn)
    monkeypatch.setattr(m, "_run_watchdog", AsyncMock())
    try:
        assert await m.start() is True
        assert m._adopted is adopt
    finally:
        if m._watchdog is not None:
            m._watchdog.cancel()
            await asyncio.gather(m._watchdog, return_exceptions=True)
    assert sent == [_sent_announce(OWNER_PORT)]
