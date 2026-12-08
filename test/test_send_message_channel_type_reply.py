"""send_message's tool reply for a ``channel_type`` send says where the route delivered it.

The route (``POST /api/send-message``) answers ``delivered_to``: ``"session"`` when a
``session="origin"`` send was injected into the cron's origin chat, or the channel type
when the session's own channel conversation took it (the bell is notified first on
that leg). The MCP tool must report that, not a fixed "sent to <channel> target"
line, which is only true of the explicit ``channel_type`` + ``target_id`` leg.

Each case runs the real tool against the real route over a local HTTP socket. The
tool's ``_post`` is the only transport seam, and it forwards the tool's own payload
and session key to the route unchanged; identity and governance vets are stubbed. The assertions read the reply text and count
the transport's sends and the bell notes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import urllib.error
import urllib.request
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import api_send_message
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.telegram.client import TELEGRAM_MAX_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_TG_KEY = "telegram:kirocrew:dm:99887766"
_TG_LINK = ChannelLink(channel_type="telegram", channel_id="99887766", thread_id="17")


@pytest.fixture
def mock_sel():
    with patch("kiro_crew.sel.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _transport():
    transport = MagicMock()
    transport.send_message = AsyncMock(return_value="tg-1")
    transport.capabilities.supports_proactive_send = True
    transport.capabilities.max_message_chars = TELEGRAM_MAX_TEXT
    return transport


def _state(transport, *, jobs=(), slot=None):
    state = MagicMock()
    state.slack_client = None
    state.owner_id = "U_OWNER"
    state._slots = {}
    state.sessions.get_origin_link.return_value = _TG_LINK
    state.sessions.get_mirror_link.return_value = None
    state.get_channel_transport.return_value = transport
    state.crons.list_jobs.return_value = list(jobs)
    state.get_slot.return_value = slot
    return state


def _governance():
    decision = MagicMock()
    decision.permitted = True
    return patch("kiro_crew.platform.governance_profiles.vet_and_audit", return_value=decision)


@contextlib.contextmanager
def _tool_against(port: int, *, strict: str):
    """Patch only the tool's plumbing; ``_post`` sends to the live test route."""
    from kiro_crew import mcp_core

    def _post(path, payload, session_key=None, **_kw):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "X-Session-Key": session_key or ""},
            method="POST",
        )
        try:
            # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- fixed http://127.0.0.1 test server, only the port and route path vary
            with urllib.request.urlopen(request, timeout=FALLBACK_TIMEOUT_SECS) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return json.loads(exc.read())

    with contextlib.ExitStack() as stack:
        for name, value in (
            ("_resolve_session_key", strict),
            ("_resolve_session_key_strict", strict),
            ("_deny_channel_agent_messaging", None),
            ("_vet_messaging_governance", None),
            ("_vet_channel_governance", None),
        ):
            stack.enter_context(patch.object(mcp_core, name, return_value=value))
        stack.enter_context(patch.object(mcp_core, "_post", side_effect=_post))
        yield


async def _run_tool(state, args, *, strict):
    from kiro_crew.mcp_tools.messaging import send_message

    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        port = client.server.port
        with _tool_against(port, strict=strict):
            return await asyncio.to_thread(send_message, "send_message", args)


@pytest.mark.asyncio
async def test_origin_injection_is_not_reported_as_a_channel_send(mock_sel):
    """A cron's ``session="origin"`` + ``channel_type`` send that its open origin
    chat took never reaches Telegram, so the Bot must not be told it did."""
    transport = _transport()
    job = MagicMock()
    job.id = "job1"
    job.name = "nightly"
    job.session_key = "dashboard:chat-1-1712793600"
    slot = MagicMock()
    slot.window_pending = False
    state = _state(transport, jobs=[job], slot=slot)

    with (
        _governance(),
        patch(
            "kiro_crew.dashboard.session_deliver.deliver",
            AsyncMock(return_value="queued"),
        ) as deliver,
    ):
        out = await _run_tool(
            state,
            {"text": "report body", "session": "origin", "channel_type": "telegram"},
            strict="cron:job1",
        )

    assert deliver.await_count == 1  # the origin chat took it
    assert transport.send_message.await_count == 0  # Telegram got nothing
    assert out == "Message injected into target session."


@pytest.mark.asyncio
async def test_own_conversation_send_names_the_conversation_and_the_bell(mock_sel):
    """``channel_type`` alone posts into this session's own conversation and
    notifies the bell first; the reply says that, with no empty target."""
    transport = _transport()
    state = _state(transport)

    with _governance():
        out = await _run_tool(
            state, {"text": "sweep done", "channel_type": "telegram"}, strict=_TG_KEY
        )

    assert transport.send_message.await_count == 1
    assert state.notify.call_count == 1
    assert out == "Message sent to the telegram conversation + notification."
