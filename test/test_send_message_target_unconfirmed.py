"""A configured-target send that broke off must not read as "delivery failed".

``send_message(channel_type=..., target_id=...)`` goes out as one platform send per
part. When a send raises (a timeout whose answer was lost, or a later part that
fails after earlier ones landed), the route cannot tell whether anything reached
the room. A Bot told "delivery failed" sends the whole message again, so the
person gets the parts that had already landed twice. The answer therefore says
the delivery was not confirmed and asks for a check first, in the same sentence
the owner-DM and own-conversation legs use.

The route is driven through aiohttp with a stand-in transport. Its answer is then
fed to the real ``send_message`` tool, so the test reads what the Bot reads.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_send_message_targeted import _channel_transport

from kiro_crew import mcp_core
from kiro_crew.dashboard.handlers import api_send_message
from kiro_crew.dashboard.handlers import messaging as mod
from kiro_crew.mcp_tools.messaging import send_message
from kiro_crew.messaging.transport import ConfiguredChannelTarget

#: Small enough that the body below goes out as several parts.
_CAP = 12
_TEXT = "aaaaaaaaaa bbbbbbbbbb cccccccccc dddddddddd"


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield


def _transport(fail_at: int):
    """A Telegram-shaped transport whose send number *fail_at* (1-based) times out."""
    transport = _channel_transport()
    transport.capabilities.max_message_chars = _CAP
    transport.capabilities.max_message_bytes = 0
    transport.configured_targets.return_value = [ConfiguredChannelTarget("topic:-100:7", "Ops")]
    transport.resolve_configured_target = AsyncMock(return_value=("-100", "7"))
    transport.may_send_to = lambda *a, **k: True
    sent: list[str] = []

    async def _send(conversation_id, text, thread_id=None):
        if len(sent) + 1 == fail_at:
            raise TimeoutError()
        sent.append(text)
        return f"tg-{len(sent)}"

    transport.send_message = AsyncMock(side_effect=_send)
    return transport, sent


async def _route(transport) -> tuple[int, dict]:
    state = MagicMock()
    state._slots = {}
    state.channel_transports = {"telegram": transport}
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/send-message",
            json={"text": _TEXT, "channel_type": "telegram", "target_id": "topic:-100:7"},
        )
        return resp.status, await resp.json()


def _tool_reply(route_body: dict) -> str:
    with (
        patch.object(mcp_core, "_post", return_value=route_body),
        patch.object(mcp_core, "require_strict_session_key", return_value=("cron:job1", None)),
        patch.object(mcp_core, "_resolve_session_key", return_value="cron:job1"),
        patch.object(mcp_core, "_deny_channel_agent_messaging", return_value=None),
        patch.object(mcp_core, "_vet_messaging_governance", return_value=None),
        patch.object(mcp_core, "_vet_channel_governance", return_value=None),
    ):
        return send_message(
            "send_message",
            {"text": _TEXT, "channel_type": "telegram", "target_id": "topic:-100:7"},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_at", [1, 2, 3])
async def test_a_send_that_broke_off_says_it_was_not_confirmed(
    mock_sel, monkeypatch, fail_at: int
) -> None:
    monkeypatch.setattr(mod, "_vet_channel_send", lambda *_a, **_k: "")
    transport, sent = _transport(fail_at)

    status, body = await _route(transport)
    reply = _tool_reply(body)

    # The parts before the failing one really were delivered.
    assert len(sent) == fail_at - 1
    assert status == 502
    assert body["code"] == "channel_delivery_failed"
    assert reply.startswith("Error: ")
    # The sibling legs' own sentence, so the Bot checks before it sends again.
    assert reply == (
        "Error: channel delivery to telegram was not confirmed; the message may or "
        "may not be in the conversation, so check it before sending it again"
    )


@pytest.mark.asyncio
async def test_a_send_that_landed_whole_is_unchanged(mock_sel, monkeypatch) -> None:
    monkeypatch.setattr(mod, "_vet_channel_send", lambda *_a, **_k: "")
    transport, sent = _transport(fail_at=0)

    status, body = await _route(transport)

    assert status == 200
    assert body == {"ok": True, "delivered_to": "telegram", "parts": len(sent)}
    assert len(sent) >= 3
