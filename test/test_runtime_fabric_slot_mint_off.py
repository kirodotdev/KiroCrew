"""With the runtime fabric switch off, two slot-mint seams call main's
``get_or_create_slot`` with main's arguments (f9666da3bac).

``POST /api/chat`` on a new key (``chat_api/chat_send.py``) and the session-control
create verb (``session_control_parts/session_create.py``) each pick the callable
by the switch and then call it. Each test turns the switch off itself, drives the
real handler, records the one call to ``state.get_or_create_slot`` and stops the
handler there, then compares the call with fixed values. The values were taken by
running this file against a ``git archive`` of f9666da3bac.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import session_control as sc

#: Main's call from a person's send on a new key (run on f9666da3bac).
_MAIN_SEND_CALL = (
    ("pin-new",),
    {
        "app": "",
        "origin": "user",
        "mode": "",
        "memory_mode": None,
        "count_user_session": True,
    },
)

#: Main's call from the create verb on a ``chat-1`` caller (run on f9666da3bac).
_MAIN_CREATE_CALL = ((None,), {"agent": "", "workspace": "default", "origin": "user"})


class _Minted(Exception):
    """Raised by the recorder once the mint call is captured, so nothing runs after."""


def _record_mint(monkeypatch, state, calls: list) -> None:
    def record(*args, **kwargs):
        calls.append((args, kwargs))
        raise _Minted

    monkeypatch.setattr(state, "get_or_create_slot", record)


def _owner_send(state, body: dict) -> web.Request:
    raw = json.dumps(body).encode()
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST",
        "/api/chat",
        app=app,
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        payload=BodyStreamPayload(raw),
    )
    req["app"] = ""
    req["user"] = "local-app"
    req["is_dashboard_user"] = True
    req["internal_auth"] = False

    async def _json():
        return body

    req.json = _json  # type: ignore[method-assign]
    return req


def test_off_a_send_on_a_new_key_mints_with_mains_arguments(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _make_state(tmp_path)
    calls: list = []
    _record_mint(monkeypatch, state, calls)

    request = _owner_send(state, {"slot": "pin-new", "message": "hi"})
    with pytest.raises(_Minted):
        asyncio.run(chat_handlers.api_chat(request))

    assert calls == [_MAIN_SEND_CALL]


def test_off_the_create_verb_mints_with_mains_arguments(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    calls: list = []
    _record_mint(monkeypatch, state, calls)

    with pytest.raises(_Minted):
        asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))

    assert calls == [_MAIN_CREATE_CALL]
