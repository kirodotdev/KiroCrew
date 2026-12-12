"""Main's answer with the runtime fabric off, and today's answer on, for one more row.

N1: gatewayd's ``http_grant`` and ``http_revoke`` frames are runtime fabric control
frames. Off, neither is a control frame (``_serve_control_frame`` answers ``False`` and
writes nothing), as on main; on, the daemon answers them.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.mcp_gateway.daemon import control


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request, monkeypatch) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    return request.param


@pytest.mark.asyncio
@pytest.mark.parametrize("frame_type", ["http_grant", "http_revoke"])
async def test_an_http_grant_frame_is_a_control_frame_only_on(fabric, frame_type, monkeypatch):
    from kiro_crew.mcp_gateway import http_front, socketsec

    monkeypatch.setattr(socketsec, "get_peer_pid", lambda _w: 1)
    monkeypatch.setattr(http_front, "apply_revoke", lambda *a: {"type": "http-revoked"})
    monkeypatch.setattr(http_front, "prepare_per_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(http_front, "apply_grant", lambda *a: {"type": "http-refused"})
    monkeypatch.setattr(control, "_audit_http_grant", lambda *a: None)
    writer = MagicMock()
    writer.drain = AsyncMock()
    served = await control._serve_control_frame({"type": frame_type}, writer, MagicMock(), None)
    if fabric:
        assert served is True
        assert json.loads(writer.write.call_args[0][0])["type"].startswith("http-")
    else:
        assert served is False
        writer.write.assert_not_called()

