"""Regression tests for the ``POST /api/apps/<name>/token`` auth-bypass matcher."""

from __future__ import annotations

import pytest
from token_auth_helpers import (  # noqa: F401 -- registers the autouse clear_nonces fixture
    _make_request,
    _ok_handler,
    clear_nonces,
)

from kiro_crew.dashboard.token_auth import token_auth_middleware


@pytest.mark.asyncio
async def test_app_token_exchange_bypass_rejects_trailing_newline() -> None:
    mw = token_auth_middleware()
    allowed_req = _make_request(path="/api/apps/notes/token", method="POST")
    allowed_resp = await mw(allowed_req, _ok_handler)
    assert allowed_resp.status == 200

    newline_req = _make_request(path="/api/apps/notes/token\n", method="POST")
    newline_resp = await mw(newline_req, _ok_handler)
    assert newline_resp.status == 403
