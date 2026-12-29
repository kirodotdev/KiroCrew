"""Google and GitHub sign-ins: the real lifetime, a blocked account.

The sign-in service is a loopback server, so the wire calls, the status rules, the
store and the refresh lock run as in production. No test reaches Kiro.
"""

from __future__ import annotations

from datetime import datetime, timezone

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_kas_login_loopback import (  # noqa: F401 - loopback_shape is a fixture
    _hit_callback,
    _poll_until_terminal,
    _state_from,
    loopback_shape,
)

from kiro_crew.auth.refresh import RefreshRejected, ensure_fresh
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import resolve_signed_in

_ARN = "arn:aws:codewhisperer:us-east-1:1:profile/x"
_SUPPORT = (
    "There was an error signing in. Please contact Support "
    "(https://support.aws.amazon.com/#/contacts/kiro) for assistance. Reference: ref-1"
)


class _Service:
    """A sign-in service whose code is approved at the first poll."""

    def __init__(self) -> None:
        self.poll: dict = {
            "status": "authorized",
            "accessToken": "at-code",
            "refreshToken": "rt-code",
            "profileArn": _ARN,
            "identityProvider": "google",
        }
        self.refresh: tuple[int, object] = (
            200,
            {"accessToken": "at-real", "refreshToken": "rt-real", "expiresIn": 1200},
        )
        self.exchange: tuple[int, object] = (200, {})
        self.renewed: list[str] = []

    async def start(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "deviceCode": "dc",
                "userCode": "ABCD-EFGH",
                "verificationUri": "https://app.kiro.dev/account/device",
                "verificationUriComplete": "https://app.kiro.dev/account/device?user_code=A",
            }
        )

    async def answer_poll(self, _request: web.Request) -> web.Response:
        return web.json_response(self.poll)

    async def answer_refresh(self, request: web.Request) -> web.Response:
        self.renewed.append((await request.json())["refreshToken"])
        status, body = self.refresh
        if status == 0:  # no answer at all
            assert request.transport is not None
            request.transport.close()
        return web.json_response(body, status=status or 200)

    async def answer_exchange(self, _request: web.Request) -> web.Response:
        status, body = self.exchange
        return web.json_response(body, status=status)


@pytest_asyncio.fixture
async def social(monkeypatch):
    svc = _Service()
    app = web.Application()
    app.router.add_post("/oauth/device/authorization", svc.start)
    app.router.add_post("/oauth/device/poll", svc.answer_poll)
    app.router.add_post("/oauth/token", svc.answer_exchange)
    app.router.add_post("/refreshToken", svc.answer_refresh)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("KIRO_AUTH_SERVICE_URL", str(server.make_url("")).rstrip("/"))
    try:
        yield svc
    finally:
        await server.close()


async def _sign_in_with_code(store: TokenStore) -> dict:
    service = KasLoginService(store)
    try:
        begun = await service.begin_device("google")
        return await service.poll_device(begun["login_id"])
    finally:
        await service.close()


def _minutes_left(token: KasToken) -> int:
    return round((token.expires_at - datetime.now(timezone.utc)).total_seconds() / 60)


# ── the real lifetime of a code sign-in ──


@pytest.mark.asyncio
async def test_a_code_sign_in_learns_its_real_lifetime(tmp_path, social):
    store = TokenStore(tmp_path)
    assert (await _sign_in_with_code(store))["status"] == "authorized"
    token = store.load("social")
    assert (token.access_token, token.refresh_token) == ("at-real", "rt-real")
    assert _minutes_left(token) == 20
    assert social.renewed == ["rt-code"]


@pytest.mark.asyncio
async def test_a_code_sign_in_that_names_its_lifetime_is_not_renewed(tmp_path, social):
    social.poll["expiresIn"] = 1800
    store = TokenStore(tmp_path)
    await _sign_in_with_code(store)
    assert _minutes_left(store.load("social")) == 30
    assert social.renewed == []


@pytest.mark.parametrize(
    "answer",
    [
        (400, {"message": "no"}),
        (401, {"message": "no"}),
        (403, {"message": "no"}),
        (429, {"message": "slow"}),
        (500, {"message": "boom"}),
        (0, None),
        (200, {}),
        (200, []),
        (200, None),
        (200, {"accessToken": None, "refreshToken": "rt-real", "expiresIn": 1200}),
        (200, {"accessToken": "", "refreshToken": "rt-real", "expiresIn": 1200}),
        (200, {"accessToken": "at-real", "refreshToken": "rt-real", "expiresIn": 10**300}),
    ],
    ids=str,
)
@pytest.mark.asyncio
async def test_a_failed_early_renewal_keeps_the_sign_in(tmp_path, social, answer):
    """Whatever the early renewal meets, the approved sign-in stays, reads signed in,
    and is renewed at its usual time as if the early one had never been tried."""
    social.refresh = answer
    store = TokenStore(tmp_path)
    assert (await _sign_in_with_code(store))["status"] == "authorized"
    token = resolve_signed_in(store)
    assert token is not None
    assert (token.access_token, token.refresh_token) == ("at-code", "rt-code")
    assert _minutes_left(token) == 60
    assert store.refresh_rejected("social") is None

    social.refresh = (200, {"accessToken": "at-later", "expiresIn": 1200})
    token.expires_at = datetime.now(timezone.utc)
    store.save(token)
    async with aiohttp.ClientSession() as session:
        assert (await ensure_fresh(store, token, session=session)).access_token == "at-later"


@pytest.mark.asyncio
async def test_a_sign_in_refused_at_its_usual_renewal_is_still_recorded(tmp_path, social):
    social.refresh = (401, {"message": "no"})
    store = TokenStore(tmp_path)
    await _sign_in_with_code(store)
    token = store.load("social")
    token.expires_at = datetime.now(timezone.utc)
    store.save(token)
    async with aiohttp.ClientSession() as session:
        with pytest.raises(RefreshRejected):
            await ensure_fresh(store, token, session=session)
    assert resolve_signed_in(store) is None


# ── a blocked account ──


async def _browser_sign_in(store: TokenStore) -> tuple[str, dict]:
    service = KasLoginService(store)
    try:
        begun = await service.begin_loopback("google")
        page = await _hit_callback(
            begun["port"],
            {"login_option": "google", "code": "c", "state": _state_from(begun["auth_url"])},
        )
        return page, await _poll_until_terminal(service, begun["login_id"])
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_a_blocked_account_is_told_so_and_gets_no_code(
    tmp_path, social, loopback_shape  # noqa: F811
):
    social.exchange = (401, {"message": _SUPPORT})
    store = TokenStore(tmp_path)
    page, result = await _browser_sign_in(store)
    assert result == {"status": "error", "code": "account_blocked"}
    # The tab says the same, and sends nobody to a code that would fail too.
    assert "Kiro blocked this account" in page
    assert "https://support.aws.amazon.com/#/contacts/kiro" in page
    assert "code shown there" not in page
    assert "ref-1" not in page
    assert store.resolve() is None


@pytest.mark.parametrize(
    "answer",
    [
        (401, {"message": "New signups are paused."}),
        (401, {"message": None}),
        (401, ["https://support.aws.amazon.com/#/contacts/kiro"]),
        (401, "not json"),
        (400, {"message": _SUPPORT}),
        (403, {"message": _SUPPORT}),
        (409, {"message": "This e-mail already signs in another way."}),
        (429, {"message": "slow"}),
        (500, {"message": _SUPPORT}),
    ],
    ids=str,
)
@pytest.mark.asyncio
async def test_any_other_failed_exchange_still_offers_a_code(
    tmp_path, social, loopback_shape, answer  # noqa: F811
):
    social.exchange = answer
    page, result = await _browser_sign_in(TokenStore(tmp_path))
    assert result["code"] == "loopback_exchange_failed"
    assert "code shown there" in page
