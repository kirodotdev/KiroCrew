"""The listener's answer to "can this browser reach you?", and hits that prove nothing.

The listener is real, on an ephemeral loopback port. Tests play the dashboard's page, a
stranger's page and the sign-in page by GETting it with aiohttp.
"""

from __future__ import annotations

import urllib.parse
from types import SimpleNamespace

import aiohttp
import pytest
from test_kas_login_external_idp import _happy_session, _portal_leg
from test_kas_login_external_idp import _service as _organization_service
from test_kas_login_loopback import (  # noqa: F401 - loopback_shape is a fixture
    _FakeResp,
    _poll_until_terminal,
    _service,
    loopback_shape,
)

from kiro_crew.auth.login import portal
from kiro_crew.auth.store import TokenStore

PAGE = "http://localhost:5476"
_OK = {"accessToken": "at", "expiresIn": 3600, "profileArn": "arn:aws:kiro::1:profile/s"}


async def _get(port, path, query=None, *, origin=None):
    url = f"http://127.0.0.1:{port}{path}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    headers = {"Origin": origin} if origin else {}
    async with aiohttp.ClientSession() as client:
        async with client.get(url, headers=headers, allow_redirects=False) as resp:
            return resp.status, await resp.text(), resp.headers


def _query(url):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["google", "github", "external_idp"])
async def test_the_page_that_began_the_sign_in_reads_the_value_once(
    tmp_path, loopback_shape, monkeypatch, provider  # noqa: F811
):
    fixed = SimpleNamespace(token_urlsafe=lambda _n: "the-answer")
    monkeypatch.setattr("kiro_crew.auth.login.reach.secrets", fixed)
    monkeypatch.setattr(portal, "generate_state", lambda *_a: "the-state")
    monkeypatch.setattr(portal, "generate_code_verifier", lambda: "the-verifier")
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback(provider, page_origin=PAGE)
    try:
        # The address it asks is the one the sign-in comes back to, host included.
        assert begin["reach_url"] == f"{_query(begin['auth_url'])['redirect_uri']}/reach-check"
        status, text, headers = await _get(begin["port"], "/reach-check", origin=PAGE)
        # Its own random value, so it names nothing of the sign-in, and is not asked twice.
        assert (status, text, begin["reach_check"]) == (200, "the-answer", "the-answer")
        assert "the-answer" not in begin["auth_url"] and begin["login_id"] != "the-answer"
        assert headers["Access-Control-Allow-Origin"] == PAGE
        assert headers["Cache-Control"] == "no-store"
        assert (await _get(begin["port"], "/reach-check", origin=PAGE))[0] == 404
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    finally:
        await service.cancel(begin["login_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "began_from, asks",
    [
        (PAGE, "https://stranger.example"),
        (PAGE, "http://localhost:3000"),
        (PAGE, "null"),
        (PAGE, None),
        ("null", "null"),
        ("", None),
    ],
)
async def test_no_other_page_gets_the_value_or_uses_it_up(
    tmp_path, loopback_shape, began_from, asks  # noqa: F811
):
    service, _ = _service(tmp_path)
    begin = await service.begin_loopback("google", page_origin=began_from)
    try:
        status, text, headers = await _get(begin["port"], "/reach-check", origin=asks)
        assert status == 404
        assert begin["reach_check"] not in text
        assert "Access-Control-Allow-Origin" not in headers
        if began_from == PAGE:
            assert (await _get(begin["port"], "/reach-check", origin=PAGE))[0] == 200
    finally:
        await service.cancel(begin["login_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [None, "", "not-ours", ".c3RyYW5nZXI"])
@pytest.mark.parametrize("extra", [{"code": "x"}, {"error": "access_denied"}, {}])
@pytest.mark.parametrize("path", ["/oauth/callback", "/signin/callback", "/oauth/callback/"])
async def test_a_hit_that_proves_nothing_changes_nothing(
    tmp_path, loopback_shape, path, extra, state  # noqa: F811
):
    service, session = _service(tmp_path, responses=[_FakeResp(200, _OK)])
    begin = await service.begin_loopback("google", page_origin=PAGE)
    query = {"login_option": "google", **extra, **({} if state is None else {"state": state})}
    await _get(begin["port"], path, query)
    assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    mine = {"login_option": "google", "code": "mine", "state": _query(begin["auth_url"])["state"]}
    _, page, _ = await _get(begin["port"], "/oauth/callback", mine)
    assert "Login complete" in page
    assert (await _poll_until_terminal(service, begin["login_id"]))["status"] == "authorized"
    assert [body["code"] for _, body in session.calls] == ["mine"]


@pytest.mark.asyncio
async def test_strays_between_the_two_organization_legs_change_nothing(
    tmp_path, loopback_shape  # noqa: F811
):
    service = _organization_service(tmp_path, _happy_session())
    begin = await service.begin_loopback("external_idp", page_origin=PAGE)
    port, state = begin["port"], _query(begin["auth_url"])["state"]
    await _get(port, "/signin/callback", {"login_option": "external_idp"})
    _, _, headers = await _get(port, "/signin/callback", _portal_leg(state))
    for stray in ({"code": "x"}, {"error": "access_denied"}, {"code": "x", "state": state}):
        await _get(port, "/oauth/callback", stray)
        assert await service.poll_device(begin["login_id"]) == {"status": "pending"}
    await _get(
        port, "/oauth/callback", {"code": "c", "state": _query(headers["Location"])["state"]}
    )
    assert (await _poll_until_terminal(service, begin["login_id"]))["status"] == "authorized"
    assert TokenStore(tmp_path).load("external_idp") is not None
