"""A Work account signs in with a code where the browser cannot come back to Kiro Crew.

A scripted session answers by address: the organization lookup, the provider's discovery
document, its code and token endpoints, and the control plane's profile list.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone

import aiohttp
import pytest
from aiohttp import web
from test_kas_login_api import _FakeRequest, _mute_sel  # noqa: F401 - autouse here too

from kiro_crew import cli_kas_login
from kiro_crew.auth import refresh
from kiro_crew.auth import service as auth_service
from kiro_crew.auth.login import control_plane, external_idp, external_idp_device
from kiro_crew.auth.login.device_code_setting import CODE_SIGN_IN_EXTRA_KEY
from kiro_crew.auth.refresh import RefreshError, _refresh_external_idp
from kiro_crew.auth.service import InvalidExternalIdpInputError, KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard.handlers import kas_login
from kiro_crew.testing.clock import ManualClock

_ISSUER = "https://idp.example.com/tenant"
_ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/USUSUSUSUSUS"
_DOC = {
    "issuer": _ISSUER,
    "authorization_endpoint": "https://idp.example.com/authorize",
    "token_endpoint": "https://idp.example.com/token",
    "device_authorization_endpoint": "https://idp.example.com/device",
}
_ORG = {"issuerUrl": _ISSUER, "clientId": "app-1", "scopes": ["read", "write"], "audience": None}
_CODE = {
    "device_code": "secret-device-code",
    "user_code": "ABCD-EFGH",
    "verification_uri": "https://idp.example.com/activate",
    "expires_in": 900,
    "interval": 5,
}
_TOKEN = {"access_token": "secret-access", "refresh_token": "secret-refresh", "expires_in": 3600}


class _Resp:
    def __init__(self, status: int, body: object):
        self.status = status
        self._raw = body if isinstance(body, bytes) else json.dumps(body).encode()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    @property
    def content(self):
        return self

    async def iter_chunked(self, _size):
        yield self._raw

    async def text(self):
        return self._raw.decode()

    async def json(self, *, content_type=None):
        return json.loads(self._raw)


class _World:
    """The services by address. *lookup* and *polls* are scripts, the last answer repeating."""

    closed = False

    def __init__(self, **over):
        self.lookup = over.pop("lookup", {"us-east-1": (200, _ORG)})
        self.doc = {**_DOC, **over.pop("doc", {})}
        self.code = over.pop("code", (200, _CODE))
        self.polls = over.pop("polls", [(200, _TOKEN)])
        self.profiles = over.pop("profiles", [{"arn": _ARN, "profileName": "US"}])
        assert not over
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **options):
        assert options["allow_redirects"] is False
        return _Resp(200, self.doc)

    def post(
        self, url, *, json=None, data=None, headers=None, proxy=None, allow_redirects=True
    ):  # noqa: A002
        self.calls.append((url, json or data or {}))
        if url.endswith("/GetLoginMetadata"):
            assert allow_redirects is False and "Authorization" not in headers
            region = url.split(".")[1]
            answer = self.lookup.get(region, (403, {"message": "no"}))
            return _Resp(*answer)
        if "kiro.dev" in url:
            if headers["X-Amz-Target"] == control_plane.SETTINGS_TARGET:
                return _Resp(200, {"enterpriseManagementStatus": "DISABLED"})
            assert headers["TokenType"] == "EXTERNAL_IDP"
            return _Resp(200, {"profiles": self.profiles if "us-east-1" in url else []})
        assert allow_redirects is False
        if url == self.doc["device_authorization_endpoint"]:
            return _Resp(*self.code)
        assert url == self.doc["token_endpoint"]
        answer = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        if isinstance(answer, BaseException):
            raise answer
        return _Resp(*answer)

    def asked(self, end: str) -> list[tuple[str, dict]]:
        return [call for call in self.calls if call[0].endswith(end)]

    async def close(self):
        self.closed = True


def _service(tmp_path, world) -> KasLoginService:
    return KasLoginService(TokenStore(tmp_path), session=world)


async def _begin(tmp_path, world, **kwargs):
    service = _service(tmp_path, world)
    begun = await service.begin_device(
        "external_idp", **(kwargs or {"external_idp_domain": "me@Example.com"})
    )
    _due(service, begun)
    return service, begun


def _due(service, begun) -> None:
    """Let the next poll ask the provider again without waiting out its interval."""
    service._pending[begun["login_id"]].next_poll = 0.0


# --- the whole sign-in ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_work_account_signs_in_with_a_code(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    world = _World(polls=[(400, {"error": "authorization_pending"}), (200, _TOKEN)])
    service, begun = await _begin(tmp_path, world)
    # No complete address from this provider, so the plain one is shown.
    assert begun["verification_uri_complete"] == _CODE["verification_uri"]
    assert begun["user_code"] == "ABCD-EFGH"
    assert "secret" not in json.dumps(begun)
    # Only the domain leaves this computer, never the address before the @.
    assert world.asked("/GetLoginMetadata")[0][1] == {"domainName": "example.com"}
    assert world.asked("/device")[0][1] == {
        "client_id": "app-1",
        "scope": "read write offline_access",
    }
    assert await service.poll_device(begun["login_id"]) == {"status": "pending"}
    _due(service, begun)
    assert await service.poll_device(begun["login_id"]) == {
        "status": "authorized",
        "provider": "ExternalIdp",
    }
    saved = TokenStore(tmp_path).resolve()
    assert (saved.identity, saved.auth_method, saved.region) == (
        "external_idp",
        "external_idp",
        "us-east-1",
    )
    assert (saved.profile_arn, saved.client_id) == (_ARN, "app-1")
    assert saved.token_endpoint == _DOC["token_endpoint"]
    assert saved.extra[CODE_SIGN_IN_EXTRA_KEY] is True
    assert "secret" not in caplog.text and "Example.com" not in caplog.text


@pytest.mark.asyncio
async def test_the_providers_complete_address_is_shown_when_it_sends_one(tmp_path):
    complete = "https://idp.example.com/activate?user_code=ABCD-EFGH"
    world = _World(code=(200, {**_CODE, "verification_uri_complete": complete}))
    _, begun = await _begin(tmp_path, world)
    assert begun["verification_uri_complete"] == complete


@pytest.mark.asyncio
async def test_a_complete_address_on_another_site_is_not_shown_as_the_companys(tmp_path):
    other = "https://elsewhere.example.net/activate?user_code=ABCD-EFGH"
    world = _World(code=(200, {**_CODE, "verification_uri_complete": other}))
    _, begun = await _begin(tmp_path, world)
    assert begun["verification_uri_complete"] == _CODE["verification_uri"]


@pytest.mark.asyncio
async def test_a_profile_that_turned_codes_off_is_refused_here_too(tmp_path):
    off = {"optInFeatures": {"deviceCodeSignIn": {"toggle": "OFF"}}}
    world = _World(profiles=[{"arn": _ARN, "profileName": "US", **off}])
    service, begun = await _begin(tmp_path, world)
    assert await service.poll_device(begun["login_id"]) == {
        "status": "error",
        "code": "device_code_sign_in_off",
    }
    assert TokenStore(tmp_path).resolve() is None


# --- finding the organization -----------------------------------------------------------


def test_lookup_regions_cover_each_cps_host_once_in_table_order():
    regions = external_idp_device._LOOKUP_REGIONS
    table = external_idp_device.kiro_cps_hosts.CPS_ENDPOINTS
    assert regions == ("us-east-1", "eu-central-1", "us-gov-west-1", "us-gov-east-1")
    assert [table[region] for region in regions] == list(dict.fromkeys(table.values()))
    assert all(f".{region}." in table[region] for region in regions)


@pytest.mark.parametrize("missing", [400, 403, 404])
@pytest.mark.asyncio
async def test_a_4xx_means_try_the_next_region(tmp_path, missing):
    world = _World(
        lookup={"us-east-1": (missing, {}), "eu-central-1": (403, {}), "us-gov-west-1": (200, _ORG)}
    )
    service, begun = await _begin(tmp_path, world)
    assert [url.split(".")[1] for url, _ in world.asked("/GetLoginMetadata")] == [
        "us-east-1",
        "eu-central-1",
        "us-gov-west-1",
    ]
    assert service._pending[begun["login_id"]].region == "us-gov-west-1"


@pytest.mark.parametrize(
    "answer", [(429, {}), (500, {}), (503, {}), (302, {}), (200, b"<html>"), (200, {})]
)
@pytest.mark.asyncio
async def test_any_other_answer_ends_the_lookup(tmp_path, answer):
    world = _World(lookup={"us-east-1": answer, "eu-central-1": (200, _ORG)})
    with pytest.raises(external_idp.ExternalIdpAuthError):
        await _begin(tmp_path, world)
    assert len(world.asked("/GetLoginMetadata")) == 1


@pytest.mark.asyncio
async def test_a_typed_region_is_the_only_one_asked(tmp_path):
    world = _World(lookup={"us-east-1": (200, _ORG)})
    with pytest.raises(external_idp_device.CodeSignInError) as refused:
        await _begin(tmp_path, world, external_idp_domain="example.com", region="eu-central-1")
    assert refused.value.code == "organization_not_found"
    assert len(world.asked("/GetLoginMetadata")) == 1


@pytest.mark.parametrize(
    "typed",
    [
        "kiro.dev/start/k-abc123",
        "https://KIRO.dev/start/K-ABC123/",
        "https://kiro.dev/start/K-abc123",
    ],
)
@pytest.mark.asyncio
async def test_a_start_url_is_looked_up_without_scheme_in_one_spelling(tmp_path, typed):
    world = _World()
    await _begin(tmp_path, world, external_idp_start_url=typed)
    assert world.asked("/GetLoginMetadata")[0][1] == {"startUrl": "kiro.dev/start/K-ABC123"}


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"region": "us-east-1"}, {"external_idp_start_url": "https://acme.okta.example.com/app"}],
)
@pytest.mark.asyncio
async def test_a_code_needs_an_email_domain_or_a_kiro_start_url(tmp_path, kwargs):
    world = _World()
    with pytest.raises(InvalidExternalIdpInputError):
        await _service(tmp_path, world).begin_device("external_idp", **kwargs)
    assert world.calls == []


# --- asking for the code ------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint", [None, "", "http://idp.example.com/device", 7, "https://127.0.0.1/device"]
)
@pytest.mark.asyncio
async def test_a_provider_without_a_usable_code_address_says_so(tmp_path, endpoint):
    world = _World(doc={"device_authorization_endpoint": endpoint})
    with pytest.raises(external_idp_device.CodeSignInError) as refused:
        await _begin(tmp_path, world)
    assert refused.value.code == "work_account_code_not_offered"
    assert len(world.calls) == 1


@pytest.mark.parametrize(
    "answer",
    [
        {"error": "unauthorized_client"},
        {"error": "unsupported_grant_type"},
        {"error": "invalid_client", "error_codes": [7000218]},
    ],
)
@pytest.mark.asyncio
async def test_an_app_that_may_not_use_codes_sends_the_person_to_the_admin(tmp_path, answer):
    world = _World(code=(400, {**answer, "error_description": "secret detail"}))
    with pytest.raises(external_idp_device.CodeSignInError) as refused:
        await _begin(tmp_path, world)
    assert refused.value.code == "work_account_code_not_enabled"
    # Another provider says it only when the code is polled.
    world = _World(polls=[(400, answer)])
    service, begun = await _begin(tmp_path, world)
    assert await service.poll_device(begun["login_id"]) == {
        "status": "error",
        "code": "work_account_code_not_enabled",
    }


@pytest.mark.parametrize(
    "codes", [None, [], [700016], ["7000218"], [7000218.0], 7000218, {"code": 7000218}]
)
@pytest.mark.asyncio
async def test_other_invalid_clients_are_plain_failures(tmp_path, caplog, codes):
    answer = {"error": "invalid_client", "error_codes": codes, "error_description": "secret detail"}
    with pytest.raises(external_idp.ExternalIdpAuthError) as refused:
        await _begin(tmp_path, _World(code=(400, answer)))
    assert type(refused.value) is external_idp.ExternalIdpAuthError
    assert "invalid_client" in str(refused.value) and "secret" not in str(refused.value)
    service, begun = await _begin(tmp_path, _World(polls=[(400, answer)]))
    assert await service.poll_device(begun["login_id"]) == {"status": "error"}
    assert TokenStore(tmp_path).resolve() is None
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    "change",
    [
        {"verification_uri": "http://idp.example.com/activate"},
        {"verification_uri": None},
        {"verification_uri_complete": "javascript:alert(1)"},
        {"device_code": ""},
        {"user_code": 5},
        {"expires_in": "soon"},
        {"expires_in": 0},
        {"expires_in": -5},
        {"user_code": "AB\x1b[2J"},
        {"interval": "NaN"},
        {"interval": -1},
        {"interval": "not a number"},
    ],
)
@pytest.mark.asyncio
async def test_a_code_that_cannot_be_used_is_refused(tmp_path, change):
    with pytest.raises(external_idp.ExternalIdpAuthError):
        await _begin(tmp_path, _World(code=(200, {**_CODE, **change})))


@pytest.mark.asyncio
async def test_a_redirect_from_the_provider_is_not_followed(tmp_path):
    """Over a real connection: the target would answer a usable code."""
    hits: list[str] = []

    async def _device(_request: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect("/elsewhere")

    async def _elsewhere(_request: web.Request) -> web.Response:
        hits.append("elsewhere")
        return web.json_response(_CODE)

    app = web.Application()
    app.router.add_post("/device", _device)
    app.router.add_post("/elsewhere", _elsewhere)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    meta = external_idp.ExternalIdpMetadata(
        issuer_url=_ISSUER,
        client_id="app-1",
        scopes="read",
        authorization_endpoint=_DOC["authorization_endpoint"],
        token_endpoint=_DOC["token_endpoint"],
        device_authorization_endpoint=f"http://127.0.0.1:{port}/device",
    )
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(external_idp.ExternalIdpAuthError, match="HTTP 307"):
                await external_idp_device.request_code(meta, session=session)
    finally:
        await runner.cleanup()
    assert hits == []


@pytest.mark.asyncio
async def test_no_poll_reaches_the_provider_before_its_own_pace(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, auth_service)
    world = _World(code=(200, {**_CODE, "interval": 30}), polls=[(400, {"error": "slow_down"})])
    service = _service(tmp_path, world)
    begun = await service.begin_device("external_idp", external_idp_domain="example.com")
    for wait, asked in ((0, 0), (29.5, 0), (0.5, 1), (34.5, 1), (0.5, 2)):
        clock.advance(wait)
        assert await service.poll_device(begun["login_id"]) == {"status": "pending"}
        assert len(world.asked("/token")) == asked


# --- polling ---------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slow_down_makes_the_wait_longer_and_early_polls_ask_nobody(tmp_path):
    world = _World(polls=[(400, {"error": "slow_down"})])
    service, begun = await _begin(tmp_path, world)
    pending = service._pending[begun["login_id"]]
    assert await service.poll_device(begun["login_id"]) == {"status": "pending"}
    assert pending.auth.interval_secs == 10
    for _ in range(3):
        assert await service.poll_device(begun["login_id"]) == {"status": "pending"}
    assert len(world.asked("/token")) == 1
    for _ in range(20):
        _due(service, begun)
        await service.poll_device(begun["login_id"])
    assert pending.auth.interval_secs == 60


@pytest.mark.parametrize("asked, kept", [(0, 1), (0.2, 1), (3, 3), (600, 60), (None, 5)])
@pytest.mark.asyncio
async def test_the_providers_pace_is_kept_within_bounds(tmp_path, asked, kept):
    world = _World(code=(200, {**_CODE, "interval": asked}))
    service, begun = await _begin(tmp_path, world)
    assert service._pending[begun["login_id"]].auth.interval_secs == kept


@pytest.mark.asyncio
async def test_an_expired_code_ends_the_sign_in(tmp_path):
    world = _World(polls=[(400, {"error": "expired_token"})])
    service, begun = await _begin(tmp_path, world)
    assert await service.poll_device(begun["login_id"]) == {"status": "expired"}
    assert begun["login_id"] not in service._pending


@pytest.mark.parametrize(
    "answer", [(429, {}), (503, b"down"), aiohttp.ClientConnectionError("reset")]
)
@pytest.mark.asyncio
async def test_an_outage_while_waiting_keeps_the_sign_in(tmp_path, answer):
    world = _World(polls=[answer, (200, _TOKEN)])
    service, begun = await _begin(tmp_path, world)
    assert await service.poll_device(begun["login_id"]) == {"status": "pending"}
    _due(service, begun)
    assert (await service.poll_device(begun["login_id"]))["status"] == "authorized"


@pytest.mark.parametrize(
    "answer",
    [
        (400, {"error": "access_denied", "error_description": "secret-detail"}),
        (400, {"error": "authorization_declined", "error_description": "secret-detail"}),
        (302, {}),
        (200, {"access_token": 5}),
        (200, {**_TOKEN, "expires_in": 10**30}),
        (400, {"error": "secret_words"}),
        (200, {**_TOKEN, "refresh_token": {"a": 1}}),
        (200, b"secret-html"),
    ],
)
@pytest.mark.asyncio
async def test_a_refusal_or_an_unusable_token_ends_it_and_stores_and_logs_nothing(
    tmp_path, caplog, answer
):
    service, begun = await _begin(tmp_path, _World(polls=[answer]))
    assert await service.poll_device(begun["login_id"]) == {"status": "error"}
    assert TokenStore(tmp_path).resolve() is None
    assert "secret" not in caplog.text
    if isinstance(answer, tuple) and isinstance(answer[1], dict):
        if answer[1].get("error") == "authorization_declined":
            assert "authorization_declined" in caplog.text


@pytest.mark.asyncio
async def test_a_renewal_does_not_follow_a_redirect(tmp_path):
    """Over a real connection: the refresh token must not reach the redirect's target."""
    hits: list[str] = []

    async def _token(_request: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect("/elsewhere")

    async def _elsewhere(request: web.Request) -> web.Response:
        hits.append(await request.text())
        return web.json_response(_TOKEN)

    app = web.Application()
    app.router.add_post("/token", _token)
    app.router.add_post("/elsewhere", _elsewhere)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    token = KasToken(
        access_token="old",
        expires_at=datetime.now(timezone.utc),
        provider="ExternalIdp",
        identity="external_idp",
        refresh_token="secret-refresh",
        client_id="app-1",
        token_endpoint=f"http://127.0.0.1:{port}/token",
        scopes="offline_access",
        extra={CODE_SIGN_IN_EXTRA_KEY: True},
    )
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(RefreshError):
                await _refresh_external_idp(token, scope="", session=session)
    finally:
        await runner.cleanup()
    assert hits == []


@pytest.mark.parametrize("mark", [True, False, None, "true", 1])
@pytest.mark.asyncio
async def test_renewal_redirects_depend_on_the_code_sign_in_mark(monkeypatch, manual_clock, mark):
    manual_clock.install(monkeypatch, refresh, datetime=True)
    monkeypatch.setattr(refresh, "resolve_proxy", lambda _url: None)
    calls = []

    class Session:
        def post(self, url, **options):
            calls.append(options)
            return _Resp(200, _TOKEN)

    token = KasToken(
        access_token="old",
        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
        provider="ExternalIdp",
        identity="external_idp",
        refresh_token="secret-refresh",
        token_endpoint=_DOC["token_endpoint"],
        extra={} if mark is None else {CODE_SIGN_IN_EXTRA_KEY: mark},
    )
    renewed = await _refresh_external_idp(token, scope="", session=Session())
    assert calls[0]["allow_redirects"] is (mark is not True)
    assert renewed.extra == token.extra


# --- the dashboard's route and the terminal -------------------------------------------------------


@pytest.mark.parametrize(
    "world, body, status, code",
    [
        ({"lookup": {}}, {"external_idp_domain": "example.com"}, 400, "organization_not_found"),
        (
            {"lookup": {"us-east-1": (500, {})}},
            {"external_idp_domain": "example.com"},
            400,
            "organization_lookup_failed",
        ),
        (
            {"doc": {"device_authorization_endpoint": None}},
            {"external_idp_domain": "example.com"},
            400,
            "work_account_code_not_offered",
        ),
        (
            {"code": (401, {"error": "unauthorized_client"})},
            {"external_idp_domain": "example.com"},
            400,
            "work_account_code_not_enabled",
        ),
        (
            {"code": (500, {})},
            {"external_idp_domain": "example.com"},
            502,
            "device_authorization_failed",
        ),
        ({}, {}, 400, "invalid_external_idp"),
    ],
)
@pytest.mark.asyncio
async def test_the_route_answers_a_code_for_each_reason(tmp_path, world, body, status, code):
    service = _service(tmp_path, _World(**world))
    resp = await kas_login.api_kas_login_begin_device(
        _FakeRequest(service, {"provider": "external_idp", **body})
    )
    assert (resp.status, json.loads(resp.text)["code"]) == (status, code)


@pytest.mark.asyncio
async def test_the_terminal_signs_in_with_an_email(tmp_path, monkeypatch, capsys):
    world = _World()
    # Every read of the service's clock is a second later, so the pace passes without a wait.
    ManualClock(tick=1).install(monkeypatch, auth_service)
    monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
    monkeypatch.setattr(
        "kiro_crew.auth.service.KasLoginService", lambda store: _service(tmp_path, world)
    )
    code = await cli_kas_login._run_device_login(
        TokenStore(tmp_path),
        provider="external_idp",
        start_url="",
        region="",
        email="me@example.com",
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "code: ABCD-EFGH" in out and "Signed in to Kiro Crew with a Work account." in out
    assert "secret" not in out


@pytest.mark.parametrize("transport, there", [("device", False), ("loopback", True)])
@pytest.mark.asyncio
async def test_the_terminal_names_a_browser_only_where_one_can_work(
    tmp_path, monkeypatch, capsys, transport, there
):
    monkeypatch.setenv("KIRO_AUTH_TRANSPORT", transport)
    world = _World(doc={"device_authorization_endpoint": None})
    monkeypatch.setattr(
        "kiro_crew.auth.service.KasLoginService", lambda store: _service(tmp_path, world)
    )
    code = await cli_kas_login._run_device_login(
        TokenStore(tmp_path), provider="external_idp", start_url="", region="", email="example.com"
    )
    err = capsys.readouterr().err
    assert code == 1 and "doesn't offer sign-in with a code" in err
    assert ("open its dashboard there" in err) is there


def test_the_terminal_asks_for_an_email_or_a_start_url(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: TokenStore(tmp_path))
    parser = argparse.ArgumentParser()
    cli_kas_login.add_kas_login_parsers(parser.add_subparsers(dest="kas_action"))
    assert cli_kas_login._login(parser.parse_args(["login", "--provider", "external_idp"])) == 2
    assert "requires --email or --start-url" in capsys.readouterr().err


def test_every_poll_code_has_words_in_the_terminal():
    assert "work_account_code_not_enabled" in cli_kas_login._FAILURE_TEXT
