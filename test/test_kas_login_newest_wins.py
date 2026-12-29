"""Of two sign-ins that overlap, the one approved last is the one in use.

The sign-in service is a loopback server, so the wire calls, the status rules, the
store and the refresh lock run as in production. No test reaches Kiro.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_kas_login_external_idp import _get, _happy_session, _portal_leg, _query
from test_kas_login_loopback import (  # noqa: F401 - loopback_shape is a fixture
    _hit_callback,
    _poll_until_terminal,
    _state_from,
    loopback_shape,
)
from test_kas_login_service import _begin_oidc
from test_kas_login_service import _FakeResp as _OidcResp
from test_kas_login_service import _FakeSession as _OidcSession

from kiro_crew import cli_kas_login
from kiro_crew.auth.login import control_plane
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import resolve_signed_in

_ARN = "arn:aws:codewhisperer:us-east-1:1:profile/x"


class _Service:
    """A sign-in service whose code is approved at the first poll."""

    def __init__(self) -> None:
        self.poll: dict = {
            "status": "authorized",
            "accessToken": "at-code",
            "refreshToken": "rt-code",
            "profileArn": _ARN,
            "identityProvider": "google",
            "expiresIn": 3600,
        }
        self.exchange: tuple[int, object] = (200, {})
        self.on_poll = None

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
        if self.on_poll is not None:
            self.on_poll()
        return web.json_response(self.poll)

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
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("KIRO_AUTH_SERVICE_URL", str(server.make_url("")).rstrip("/"))
    try:
        yield svc
    finally:
        await server.close()


def _builder_id() -> KasToken:
    return KasToken(
        access_token="at-builder",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="BuilderId",
        identity="builder_id",
        refresh_token="rt-builder",
        client_id="cid",
        client_secret="cs",
    )


@pytest.mark.asyncio
async def test_a_shell_sign_in_that_finishes_last_is_the_one_in_use(
    tmp_path, social, monkeypatch, capsys
):
    """`kirocrew kas login --provider google` waits for its code while the dashboard
    signs in with Builder ID. The code is approved last, so Google is the account."""
    store = TokenStore(tmp_path)
    monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
    assert store.resolve() is None  # nothing to replace when the command starts

    def _dashboard_lands_first() -> None:
        store.bump_signin_generation()
        store.save(_builder_id())

    social.on_poll = _dashboard_lands_first
    code = await cli_kas_login._run_device_login(
        store, provider="google", start_url="", region="", replaces=""
    )
    said = capsys.readouterr()
    assert code == 0
    assert "Signed in to Kiro Crew with Google." in said.out
    assert resolve_signed_in(store).provider == "Google"
    assert "could not be removed" not in said.err


@pytest.mark.asyncio
async def test_a_browser_sign_in_saved_late_never_replaces_a_newer_one(
    tmp_path, social, loopback_shape  # noqa: F811
):
    """The browser finished with Google, but its dashboard tab was hidden and polled
    only after a Builder ID sign-in had landed. Builder ID is the newer one."""
    social.exchange = (200, {"accessToken": "at-g", "expiresIn": 3600, "profileArn": _ARN})
    store = TokenStore(tmp_path)
    service = KasLoginService(store)
    try:
        begun = await service.begin_loopback("google")
        page = await _hit_callback(
            begun["port"],
            {"login_option": "google", "code": "c", "state": _state_from(begun["auth_url"])},
        )
        assert "Login complete" in page
        await service._pending[begun["login_id"]].task
        store.bump_signin_generation()
        store.save(_builder_id())
        result = await service.poll_device(begun["login_id"])
    finally:
        await service.close()
    assert result == {"status": "error", "code": "signed_in_during_login"}
    assert store.resolve().identity == "builder_id"
    assert store.load("social") is None


# ── Builder ID lands while a company sign-in looks up its profile ──


def _land_builder_id_during_the_lookup(store: TokenStore, monkeypatch) -> list[str]:
    """Make the profile lookup, which runs after the token arrived, land a newer sign-in."""
    real = control_plane.list_available_profiles
    landed: list[str] = []

    async def _lookup(*args, **kwargs):
        store.bump_signin_generation()
        store.save(_builder_id())
        landed.append("builder_id")
        return await real(*args, **kwargs)

    monkeypatch.setattr(control_plane, "list_available_profiles", _lookup)
    return landed


def _builder_id_stays(store: TokenStore, result: dict, landed: list[str]) -> None:
    assert landed == ["builder_id"]
    assert result == {"status": "error", "code": "signed_in_during_login"}
    assert resolve_signed_in(store).identity == "builder_id"


@pytest.mark.asyncio
async def test_a_company_code_sign_in_gives_way_to_one_that_landed_in_its_lookup(
    tmp_path, monkeypatch
):
    store = TokenStore(tmp_path)
    profile = {"arn": "arn:aws:kiro:us-east-1:1:profile/p1", "profileName": "P1"}
    answers = [
        {"accessToken": "at-idc", "refreshToken": "rt-idc", "expiresIn": 3600},
        {"profiles": [profile]},
        {"profiles": []},
    ]
    service = KasLoginService(store, session=_OidcSession([_OidcResp(200, a) for a in answers]))
    begun = await _begin_oidc(
        service, monkeypatch, "idc", start_url="https://acme.awsapps.com/start"
    )
    landed = _land_builder_id_during_the_lookup(store, monkeypatch)
    _builder_id_stays(store, await service.poll_device(begun["login_id"]), landed)
    assert store.load("identity_center") is None


@pytest.mark.asyncio
async def test_a_work_account_sign_in_gives_way_to_one_that_landed_in_its_lookup(
    tmp_path, loopback_shape, monkeypatch  # noqa: F811
):
    store = TokenStore(tmp_path)
    service = KasLoginService(store, session=_happy_session())
    begun = await service.begin_loopback("external_idp", region="us-east-1")
    landed = _land_builder_id_during_the_lookup(store, monkeypatch)
    state = _query(begun["auth_url"])["state"]
    _, location = await _get(begun["port"], "/signin/callback", _portal_leg(state))
    idp_state = _query(location)["state"]
    await _get(begun["port"], "/oauth/callback", {"code": "c", "state": idp_state})
    _builder_id_stays(store, await _poll_until_terminal(service, begun["login_id"]), landed)
    assert store.load("external_idp") is None


@pytest.mark.parametrize("lands_during", ["lookup", "wait"])
@pytest.mark.asyncio
async def test_a_work_account_pick_gives_way_to_a_newer_sign_in(
    tmp_path, loopback_shape, monkeypatch, lands_during  # noqa: F811
):
    """A Work account that lists several profiles waits for a pick. Builder ID lands
    during the lookup or during that wait, so the later pick stores nothing."""
    store = TokenStore(tmp_path)
    profiles = [
        {"arn": f"arn:aws:codewhisperer:us-east-1:1:profile/{n}", "profileName": n} for n in "AB"
    ]
    session = _happy_session()
    session._posts[1]._payload = {"profiles": profiles}
    service = KasLoginService(store, session=session)
    begun = await service.begin_loopback("external_idp", region="us-east-1")
    if lands_during == "lookup":
        landed = _land_builder_id_during_the_lookup(store, monkeypatch)
    state = _query(begun["auth_url"])["state"]
    _, location = await _get(begun["port"], "/signin/callback", _portal_leg(state))
    idp_state = _query(location)["state"]
    await _get(begun["port"], "/oauth/callback", {"code": "c", "state": idp_state})
    offered = await _poll_until_terminal(service, begun["login_id"])
    assert offered["status"] == "choose_profile"
    if lands_during == "wait":
        store.bump_signin_generation()
        store.save(_builder_id())
        landed = ["builder_id"]
    picked = await service.poll_device(begun["login_id"], profiles[1]["arn"])
    _builder_id_stays(store, picked, landed)
    assert store.load("external_idp") is None
