"""A send the app's messaging grant refuses writes no bell entry.

The bell copy was written before the grant was asked, so a refused send
answered 403 and still left the text in the owner's bell. The grant is now
asked first; a permitted send writes the bell once, then sends, as before.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from test_send_message_app_messaging_grant import (  # noqa: F401  (autouse fixture)
    APP,
    TG_KEY,
    TG_LINK,
    _audit,
    _governance,
    _slack,
    _state,
    _telegram,
)

from kiro_crew.dashboard.handlers import api_send_message


async def _send(state: MagicMock, body: dict, *, app: str = APP, session_key: str = ""):
    raw = json.dumps(body).encode()
    headers = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
    if session_key:
        headers["X-Session-Key"] = session_key
    req = make_mocked_request(
        "POST", "/api/send-message", headers=headers, payload=BodyStreamPayload(raw)
    )
    req.app["state"] = state
    if app:
        req["app"] = app
    # A mocked request's json() reads nothing; this handler's uncapped read calls it.
    with patch.object(type(req), "json", AsyncMock(return_value=body)):
        resp = await api_send_message(req)
    return resp.status, json.loads(resp.text)


def _telegram_state():
    transport = _telegram()
    state = _state(get_channel_transport=MagicMock(return_value=transport))
    state.sessions.get_origin_link.return_value = TG_LINK
    state.sessions.get_mirror_link.return_value = None
    return state, transport


@pytest.mark.asyncio
async def test_denied_channel_type_send_writes_no_bell_entry():
    state, transport = _telegram_state()
    gov, patched = _governance(False)
    with patched:
        status, data = await _send(
            state, {"text": "hello", "channel_type": "telegram"}, session_key=TG_KEY
        )
    assert status == 403 and data["code"] == "channel_not_permitted"
    state.notify.assert_not_called()
    transport.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_denied_slack_send_writes_no_bell_entry():
    slack = _slack()
    state = _state(slack_client=slack, owner_id="U_OWNER")
    gov, patched = _governance(False)
    with patched:
        status, _data = await _send(state, {"text": "hello", "session": "slack"})
    assert status == 403
    state.notify.assert_not_called()
    slack.post_message.assert_not_called()


# Legit uses: unchanged.


@pytest.mark.asyncio
async def test_permitted_send_writes_the_bell_once_then_sends():
    state, transport = _telegram_state()
    order: list[str] = []
    state.notify.side_effect = lambda *a, **k: order.append("bell")
    transport.send_message.side_effect = lambda *a, **k: order.append("send") or "tg-1"
    gov, patched = _governance(True)
    with patched:
        status, data = await _send(
            state, {"text": "hello", "channel_type": "telegram"}, session_key=TG_KEY
        )
    assert status == 200, data
    assert order == ["bell", "send"]
    assert state.notify.call_count == 1


@pytest.mark.asyncio
async def test_owner_send_with_no_app_is_not_vetted_and_writes_the_bell():
    state, transport = _telegram_state()
    gov, patched = _governance(False)
    with patched:
        status, data = await _send(
            state, {"text": "hello", "channel_type": "telegram"}, app="", session_key=TG_KEY
        )
    assert status == 200, data
    assert APP not in gov.messaging_vets()
    state.notify.assert_called_once()
    transport.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_text_only_send_with_no_channel_leg_still_posts_to_the_bell():
    state = _state()
    gov, patched = _governance(False)
    with patched:
        status, data = await _send(state, {"text": "hello"})
    assert status == 200, data
    state.notify.assert_called_once()
