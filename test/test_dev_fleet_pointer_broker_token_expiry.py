"""The app token exchange answers the window the app's ``?token=`` is accepted for.

An app backend presents its app token as ``?token=``, which the gateway accepts only
until the token's ``exp`` (the 5-minute link window). The exchange answers
``expires_in``, so a backend can re-exchange before the token runs out instead of
sending a doomed read that writes a ``token expired`` denial to the security log.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.dashboard import token_auth_tokens
from kiro_crew.dashboard.handlers import core as core_mod


class _Req:
    def __init__(self) -> None:
        self.match_info = {"name": "dev-fleet"}
        self.headers = {"X-App-Secret": "ok"}
        # An empty body, as a request that sends none has.
        self.content_length = 0
        self.body_exists = False
        self.content = SimpleNamespace(read=AsyncMock(return_value=b""))


@pytest.mark.asyncio
async def test_the_exchange_answers_the_window_the_query_token_is_accepted_for(
    monkeypatch,
) -> None:
    """``expires_in`` is the token's own ``exp - iat``: the shorter of its two
    windows, so a caller renewing by it never presents an expired ``?token=``."""
    monkeypatch.setattr("kiro_crew.dashboard.token_auth.validate_app_secret", lambda *_a: True)
    monkeypatch.setattr("kiro_crew.sel.sel", MagicMock)
    # The exchange checks the install again before it mints; this test is about expires_in.
    monkeypatch.setattr(
        "kiro_crew.dashboard.app_crew_api_token.still_this_install", lambda *_a: True
    )
    resp = await core_mod.api_app_token(_Req())
    assert resp.status == 200
    body = json.loads(resp.body)
    claims = json.loads(token_auth_tokens._b64url_decode(body["token"].split(".")[0]))
    assert body["expires_in"] == pytest.approx(claims["exp"] - claims["iat"], abs=1e-3)
    assert body["expires_in"] < claims["session_exp"] - claims["iat"]
