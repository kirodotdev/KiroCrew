"""AWS Builder ID sign-in in the browser: straight to AWS, and back to this computer.

The listener is real, on an ephemeral loopback port. AWS is the scripted session: it
records each request and refuses a code swap that does not match what was asked.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import urllib.parse
from unittest.mock import AsyncMock

import aiohttp
import pytest
from test_kas_login_external_idp import _client, owner  # noqa: F401 - owner is a fixture
from test_kas_login_loopback import (  # noqa: F401 - loopback_shape is a fixture
    _poll_until_terminal,
    loopback_shape,
)

from kiro_crew.auth import refresh
from kiro_crew.auth.login import builder_id
from kiro_crew.auth.service import KasLoginService, LoopbackUnavailableError
from kiro_crew.auth.store import TokenStore

HOST = "https://oidc.us-east-1.amazonaws.com"
START_URL = "https://view.awsapps.com/start"
_LAPSES = 4_102_444_800
_DEVICE = "urn:ietf:params:oauth:grant-type:device_code"


class _Resp:
    def __init__(self, status, payload):
        self.status, self._payload = status, payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def json(self, *, content_type=None):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    async def text(self):
        return json.dumps(await self.json())


class _Aws:
    """Stands in for the Region's SSO-OIDC host; ``answers`` overrides a path's answer."""

    closed = False

    def __init__(self, **answers):
        self.answers, self.calls, self.challenge = answers, [], ""

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        self.calls.append((url, json))
        name = url.rsplit("/", 1)[1]
        if name in self.answers:
            answer = self.answers[name]
            if isinstance(answer, Exception):
                raise answer
            return _Resp(*answer)
        if name == "register":
            return _Resp(
                200, {"clientId": "cid", "clientSecret": "csec", "clientSecretExpiresAt": _LAPSES}
            )
        if json["grantType"] == "refresh_token":
            assert (json["clientId"], json["clientSecret"]) == ("cid", "csec")
            return _Resp(200, {"accessToken": "at2", "refreshToken": "rt2", "expiresIn": 3600})
        digest = hashlib.sha256(json["codeVerifier"].encode()).digest()
        proved = base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == self.challenge
        if not proved or json["code"] != "good":
            return _Resp(400, {"error": "invalid_grant", "error_description": "private words"})
        return _Resp(200, {"accessToken": "at", "refreshToken": "rt", "expiresIn": 3600})

    async def close(self):
        self.closed = True


async def _begin(tmp_path, aws):
    service = KasLoginService(TokenStore(tmp_path), session=aws)
    begin = await service.begin_loopback("builder_id")
    parts = urllib.parse.urlsplit(begin["auth_url"])
    query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
    aws.challenge = query["code_challenge"]
    return service, begin, parts, query


async def _come_back(redirect_uri, **query):
    async with aiohttp.ClientSession() as client:
        async with client.get(redirect_uri, params=query) as resp:
            return await resp.text()


@pytest.mark.asyncio
async def test_it_goes_to_aws_comes_back_and_stores_a_renewable_sign_in(
    tmp_path, loopback_shape  # noqa: F811
):
    aws = _Aws()
    service, begin, parts, query = await _begin(tmp_path, aws)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"{HOST}/authorize"
    back = f"http://127.0.0.1:{begin['port']}/oauth/callback"
    assert query["redirect_uri"] == back
    # The page asks the very address AWS sends the browser back to.
    assert begin["reach_url"] == f"http://127.0.0.1:{begin['port']}/reach-check"
    assert (query["response_type"], query["code_challenge_method"]) == ("code", "S256")
    assert query["client_id"] == "cid"
    # A space between scopes, as %20: how the AWS CLI and the Amazon Q CLI write it.
    scopes = "%20".join(urllib.parse.quote(s, safe="") for s in builder_id.OIDC_SCOPES)
    assert f"&scopes={scopes}&" in begin["auth_url"]
    # Neither secret is in the address the browser is sent to.
    assert "csec" not in begin["auth_url"]

    page = await _come_back(back, code="good", state=query["state"])
    assert "Login complete" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "BuilderId"}

    (register_url, registered), (token_url, swapped) = aws.calls
    assert (register_url, token_url) == (f"{HOST}/client/register", f"{HOST}/token")
    assert registered.get("redirectUris") == ["http://127.0.0.1/oauth/callback"]
    assert registered["grantTypes"] == ["authorization_code", "refresh_token", _DEVICE]
    assert registered["issuerUrl"] == START_URL
    assert (swapped["grantType"], swapped["redirectUri"]) == ("authorization_code", back)

    token = TokenStore(tmp_path).load("builder_id")
    assert token is not None
    # It renews where it was made, and a device sign-in reuses its client.
    renewed = await refresh._refresh(token, session=aws)
    assert aws.calls[-1][0] == f"{HOST}/token"
    assert aws.calls[-1][1]["refreshToken"] == "rt"
    assert (renewed.access_token, renewed.refresh_token) == ("at2", "rt2")
    assert token.extra["start_url"] == START_URL
    reused = builder_id.stored_client(token, "us-east-1")
    assert reused is not None and reused.client_id == "cid"


@pytest.mark.parametrize(
    "answer, says",
    [
        ({}, "HTTP 400 invalid_grant"),
        ({"token": (500, {"error": "server_error"})}, "HTTP 500 server_error"),
        ({"token": (200, {"expiresIn": 1})}, "no access token"),
        ({"token": (502, ValueError("html"))}, "undecodable"),
        ({"token": aiohttp.ClientConnectionError("down")}, "down"),
    ],
)
@pytest.mark.asyncio
async def test_a_swap_aws_does_not_finish_hands_over_to_the_code(
    tmp_path, loopback_shape, answer, says  # noqa: F811
):
    service, begin, _, query = await _begin(tmp_path, _Aws(**answer))
    page = await _come_back(query["redirect_uri"], code="bad", state=query["state"])
    assert "could not finish" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert (result["status"], result["code"]) == ("error", "loopback_exchange_failed")
    assert says in result["error"]
    # Neither the code nor AWS's own text is passed on.
    assert "private words" not in result["error"]
    assert TokenStore(tmp_path).resolve() is None


@pytest.mark.asyncio
async def test_it_looks_up_the_proxy_off_the_event_loop(
    tmp_path, loopback_shape, monkeypatch  # noqa: F811
):
    threads: list[int] = []
    for module in ("oidc_browser", "builder_id"):
        lookup = f"kiro_crew.auth.login.{module}.resolve_proxy"
        monkeypatch.setattr(lookup, lambda _url: threads.append(threading.get_ident()))
    service, begin, _, query = await _begin(tmp_path, _Aws())
    await _come_back(query["redirect_uri"], code="good", state=query["state"])
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "authorized"
    assert len(threads) == 2 and threading.get_ident() not in threads


@pytest.mark.asyncio
async def test_a_refusal_on_the_aws_page_ends_it(tmp_path, loopback_shape):  # noqa: F811
    aws = _Aws()
    service, begin, _, query = await _begin(tmp_path, aws)
    page = await _come_back(query["redirect_uri"], error="access_denied", state=query["state"])
    assert "cancelled or not approved" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert (result["status"], result["code"]) == ("error", "loopback_failed")
    assert len(aws.calls) == 1


@pytest.mark.parametrize(
    "register",
    [
        (400, {"error": "invalid_request", "error_description": "private words"}),
        (407, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "a proxy's own page")),
        (200, {"clientId": "cid"}),
        aiohttp.ClientConnectionError("down"),
    ],
)
@pytest.mark.asyncio
async def test_no_client_from_aws_means_the_code_and_holds_no_port(
    tmp_path, loopback_shape, owner, monkeypatch, register  # noqa: F811
):
    def _never():
        raise AssertionError("no port is held for a sign-in that cannot start")

    monkeypatch.setattr("kiro_crew.auth.login.portal.bind_allowed_port", _never)
    audited = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.kas_login._audit",
        AsyncMock(side_effect=lambda *_a, error="": audited.append(error)),
    )
    service = KasLoginService(TokenStore(tmp_path), session=_Aws(register=register))
    client = await _client(service)
    try:
        resp = await client.post("/api/kas-login/loopback", json={"provider": "builder_id"})
        assert (resp.status, (await resp.json())["code"]) == (409, "loopback_unavailable")
    finally:
        await client.close()
    # The status and AWS's name for it, never the body.
    assert len(audited) == 1 and "private words" not in audited[0]
    if isinstance(register, tuple) and register[0] != 200:
        assert f"HTTP {register[0]}" in audited[0]


@pytest.mark.asyncio
async def test_a_sign_out_during_the_registration_stops_it(
    tmp_path, loopback_shape, owner  # noqa: F811
):
    class _SignsOut(_Resp):
        async def json(self, *, content_type=None):
            await service.logout("builder_id")
            return self._payload

    class _Slow(_Aws):
        def post(self, url, **kwargs):
            answer = super().post(url, **kwargs)
            return _SignsOut(answer.status, answer._payload)

    service = KasLoginService(TokenStore(tmp_path), session=_Slow())
    client = await _client(service)
    try:
        resp = await client.post("/api/kas-login/loopback", json={"provider": "builder_id"})
        assert (resp.status, (await resp.json())["code"]) == (409, "signed_out_during_login")
    finally:
        await client.close()
    assert not service._pending


@pytest.mark.asyncio
async def test_a_remote_install_registers_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", "device")
    aws = _Aws()
    with pytest.raises(LoopbackUnavailableError):
        await KasLoginService(TokenStore(tmp_path), session=aws).begin_loopback("builder_id")
    assert aws.calls == []


def test_the_client_secret_stays_out_of_the_repr():
    from kiro_crew.auth.login import oidc_browser

    client = builder_id.RegisteredClient("cid", "csec")
    sign_in = oidc_browser.AwsSignIn(client, "us-east-1", START_URL, "builder_id", "BuilderId")
    assert "csec" not in repr(sign_in)
