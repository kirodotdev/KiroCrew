"""Company SSO sign-in in the browser: straight to the company's AWS Region, and back here.

The listener is real, on an ephemeral loopback port. AWS and Kiro's profile hosts are the
scripted session, which records every host it is asked at.
"""

from __future__ import annotations

import asyncio
import urllib.parse
from datetime import datetime, timezone

import aiohttp
import pytest
from test_kas_login_builder_id_browser import _Aws, _come_back, _Resp
from test_kas_login_external_idp import _client, owner  # noqa: F401 - owner is a fixture
from test_kas_login_loopback import (  # noqa: F401 - loopback_shape is a fixture
    _poll_until_terminal,
    loopback_shape,
)

from kiro_crew.auth import service as service_module
from kiro_crew.auth.login import builder_id
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import TokenStore

COMMERCIAL = "https://your-company.awsapps.com/start"
GOVCLOUD = "https://start.us-gov-home.awsapps.com/directory/example"


def _arn(region: str, name: str) -> str:
    partition = "aws-us-gov" if region.startswith("us-gov-") else "aws"
    return f"arn:{partition}:codewhisperer:{region}:000000000000:profile/{name}"


class _Company(_Aws):
    """AWS and Kiro for one company; ``profiles`` maps a Region to what Kiro lists there."""

    def __init__(self, profiles=None, lookup=None, **answers):
        super().__init__(**answers)
        self.profiles, self.lookup, self.hosts = profiles or {}, lookup, []

    def post(self, url, *, json=None, headers=None, proxy=None):  # noqa: A002
        host = urllib.parse.urlsplit(url).netloc
        self.hosts.append(host)
        if host.startswith("management."):
            if isinstance(self.lookup, Exception):
                raise self.lookup
            if self.lookup:
                return _Resp(*self.lookup)
            region = host.split(".")[1]
            names = self.profiles.get(region, [])
            listed = [{"arn": _arn(region, n), "profileName": n} for n in names]
            return _Resp(200, {"profiles": listed})
        answer = self.answers.get("device_authorization")
        if url.endswith("/device_authorization") and isinstance(answer, Exception):
            raise answer
        if url.endswith("/device_authorization") and answer is None:
            self.calls.append((url, json))
            page = "https://stand-in.example/device"
            codes = {"deviceCode": "d", "userCode": "ABCD-EFGH"}
            return _Resp(
                200, {**codes, "verificationUri": page, "verificationUriComplete": page + "?c"}
            )
        return super().post(url, json=json, headers=headers, proxy=proxy)


async def _begin(tmp_path, aws, start_url=COMMERCIAL, region=""):
    service = KasLoginService(TokenStore(tmp_path), session=aws)
    begin = await service.begin_loopback("idc", start_url=start_url, region=region)
    parts = urllib.parse.urlsplit(begin["auth_url"])
    query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
    aws.challenge = query["code_challenge"]
    return service, begin, parts.netloc, query


async def _approve(service, begin, query):
    page = await _come_back(query["redirect_uri"], code="good", state=query["state"])
    return page, await _poll_until_terminal(service, begin["login_id"])


@pytest.mark.parametrize(
    "start_url, typed, sso_region, profile_region, asks",
    [
        (COMMERCIAL, "", "us-east-1", "us-east-1", {"us-east-1", "eu-central-1"}),
        (COMMERCIAL, "eu-west-1", "eu-west-1", "eu-central-1", {"us-east-1", "eu-central-1"}),
        (GOVCLOUD, "", "us-gov-west-1", "us-gov-west-1", {"us-gov-west-1", "us-gov-east-1"}),
        (
            GOVCLOUD,
            "us-gov-east-1",
            "us-gov-east-1",
            "us-gov-west-1",
            {"us-gov-west-1", "us-gov-east-1"},
        ),
    ],
)
@pytest.mark.asyncio
async def test_it_signs_in_at_the_company_region_and_stays_in_its_partition(
    tmp_path,
    loopback_shape,  # noqa: F811
    start_url,
    typed,
    sso_region,
    profile_region,
    asks,
):
    aws = _Company({profile_region: ["Dev"]})
    service, begin, host, query = await _begin(tmp_path, aws, start_url, typed)
    assert host == f"oidc.{sso_region}.amazonaws.com"
    page, result = await _approve(service, begin, query)
    assert "company account is confirmed" in page
    assert result == {"status": "authorized", "provider": "Enterprise"}
    assert set(aws.hosts) == {host} | {f"management.{r}.kiro.dev" for r in asks}

    token = TokenStore(tmp_path).load("identity_center")
    assert token is not None
    assert (token.region, token.profile_arn) == (sso_region, _arn(profile_region, "Dev"))
    assert token.extra["start_url"] == start_url
    reused = builder_id.stored_client(token, sso_region)
    assert reused is not None and reused.client_id == "cid"


@pytest.mark.asyncio
async def test_several_profiles_ask_which_one(tmp_path, loopback_shape):  # noqa: F811
    aws = _Company({"us-east-1": ["Dev", "Ops"]})
    service, begin, _, query = await _begin(tmp_path, aws)
    page, result = await _approve(service, begin, query)
    assert "choose a Kiro profile" in page
    assert (result["status"], [p["name"] for p in result["profiles"]]) == (
        "choose_profile",
        ["Dev", "Ops"],
    )
    assert TokenStore(tmp_path).resolve() is None
    ops = _arn("us-east-1", "Ops")
    assert (await service.poll_device(begin["login_id"], ops))["status"] == "authorized"
    stored = TokenStore(tmp_path).load("identity_center")
    assert stored is not None and stored.profile_arn == ops


@pytest.mark.parametrize(
    "lookup, tab, answer",
    [
        (None, "Ask your administrator", {"code": "no_kiro_profile"}),
        (
            (403, {"__type": "AccessDeniedException"}),
            "sign you in",
            {
                "code": "profile_lookup_failed",
                "refusal": {"status": 403, "type": "AccessDeniedException"},
            },
        ),
        (
            (400, {"__type": "AccessDeniedException", "reason": "KMS_AccessDeniedException"}),
            "sign you in",
            {"code": "organization_blocked"},
        ),
        (
            (429, {}),
            "sign you in",
            {"code": "profile_lookup_throttled", "refusal": {"status": 429}},
        ),
        (
            aiohttp.ClientConnectionError("down"),
            "sign you in",
            {"code": "profile_lookup_failed"},
        ),
        (asyncio.TimeoutError(), "sign you in", {"code": "profile_lookup_failed"}),
    ],
)
@pytest.mark.asyncio
async def test_no_profile_and_a_failed_lookup_answer_as_the_code_does(
    tmp_path, loopback_shape, lookup, tab, answer  # noqa: F811
):
    service, begin, _, query = await _begin(tmp_path, _Company(lookup=lookup))
    page, result = await _approve(service, begin, query)
    # The tab names no code: with no profile none follows.
    assert tab in page and "code shown there" not in page
    assert result == {"status": "error", **answer}
    assert TokenStore(tmp_path).resolve() is None


_REFUSED = (400, {"error": "invalid_request", "error_description": "Invalid start url provided"})


@pytest.mark.parametrize(
    "answers, sent",
    [
        # AWS registers a client for some portals that do not exist; the code tells.
        ({"device_authorization": _REFUSED}, {"start_url": COMMERCIAL}),
        ({"register": _REFUSED}, {"start_url": COMMERCIAL}),
        ({}, {"start_url": "http://not-https.example/start"}),
        ({}, {"start_url": COMMERCIAL, "region": "not a region"}),
        ({}, {}),
    ],
)
@pytest.mark.asyncio
async def test_what_aws_would_not_take_opens_no_page(
    tmp_path, loopback_shape, owner, monkeypatch, answers, sent  # noqa: F811
):
    def _never():
        raise AssertionError("no port is held for a sign-in that cannot start")

    monkeypatch.setattr("kiro_crew.auth.login.portal.bind_allowed_port", _never)
    client = await _client(KasLoginService(TokenStore(tmp_path), session=_Company(**answers)))
    try:
        resp = await client.post("/api/kas-login/loopback", json={"provider": "idc", **sent})
        body = await resp.json()
        assert (resp.status, body["code"], body["reason"]) == (409, "loopback_unavailable", "")
    finally:
        await client.close()


@pytest.mark.parametrize(
    "answer, says",
    [
        ((429, {"error": "slow_down", "error_description": "private words"}), "HTTP 429 slow_down"),
        ((401, {"error": "invalid_client"}), "HTTP 401 invalid_client"),
        ((503, {}), "HTTP 503"),
        ((200, {}), "missing 'deviceCode'"),
        (asyncio.TimeoutError(), "TimeoutError"),
        (aiohttp.ClientConnectionError("private words"), "ClientConnectionError"),
    ],
)
@pytest.mark.asyncio
async def test_a_check_aws_does_not_answer_still_opens_the_page(
    tmp_path, loopback_shape, caplog, answer, says  # noqa: F811
):
    aws = _Company({"us-east-1": ["Dev"]}, device_authorization=answer)
    service, begin, host, query = await _begin(tmp_path, aws)
    assert host == "oidc.us-east-1.amazonaws.com"
    _, result = await _approve(service, begin, query)
    assert result == {"status": "authorized", "provider": "Enterprise"}
    assert says in caplog.text and "private words" not in caplog.text


@pytest.mark.asyncio
async def test_a_start_url_with_its_own_profile_always_takes_a_code(
    tmp_path, loopback_shape, owner, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(service_module, "idc_profile", lambda _url: object())
    aws = _Company()
    client = await _client(KasLoginService(TokenStore(tmp_path), session=aws))
    try:
        resp = await client.post(
            "/api/kas-login/loopback", json={"provider": "idc", "start_url": COMMERCIAL}
        )
        body = await resp.json()
        assert (resp.status, body["code"], body["reason"]) == (
            409,
            "loopback_unavailable",
            "code_only",
        )
    finally:
        await client.close()
    assert aws.calls == []


@pytest.mark.asyncio
async def test_a_newer_sign_in_during_the_lookup_is_kept(tmp_path, loopback_shape):  # noqa: F811
    from kiro_crew.auth.store import KasToken

    newer = KasToken(
        access_token="newer",
        expires_at=datetime(2100, 1, 1, tzinfo=timezone.utc),
        provider="BuilderId",
        identity="builder_id",
    )

    class _Slow(_Company):
        def post(self, url, **kwargs):
            if "management." in url:
                service._store.save(newer)
                service._store.bump_signin_generation()
            return super().post(url, **kwargs)

    service, begin, _, query = await _begin(tmp_path, _Slow({"us-east-1": ["Dev"]}))
    tab, result = await _approve(service, begin, query)
    assert "company account is confirmed" in tab and "Login complete" not in tab
    assert result == {"status": "error", "code": "signed_in_during_login"}
    assert TokenStore(tmp_path).load("identity_center") is None


_TEXT = "You can't sign in because your organization's security rules don't allow this connection"
_RULES = [
    {"error": "access_denied", "reason": "A_NETWORK_RULE"},
    {"error": "invalid_request", "reason": "KMS_DisabledException"},
]
#: The nearest answers that name no rule of the organization's.
_OTHERS = [
    {"error": "access_denied"},
    {"error": "access_denied", "reason": ""},
    {"error": "access_denied", "error_description": "your organization's network policy"},
    {"error": "invalid_request", "reason": "Other"},
]


@pytest.mark.parametrize("step", ["register", "device_authorization"])
@pytest.mark.parametrize("body, rule", [(b, True) for b in _RULES] + [(b, False) for b in _OTHERS])
@pytest.mark.asyncio
async def test_a_rule_of_the_organization_met_at_the_start_is_named(
    tmp_path, loopback_shape, owner, step, body, rule  # noqa: F811
):
    aws = _Company(**{step: (400, body)})
    client = await _client(KasLoginService(TokenStore(tmp_path), session=aws))
    try:
        sent = {"provider": "idc", "start_url": COMMERCIAL}
        resp = await client.post("/api/kas-login/loopback", json=sent)
        answer = await resp.json()
    finally:
        await client.close()
    if rule:
        assert (resp.status, answer["code"]) == (400, "organization_blocked")
        assert answer["error"].startswith(_TEXT)
    elif step == "device_authorization" and body["error"] != "invalid_request":
        assert resp.status == 200  # it says nothing about the start URL: the page opens
    else:
        assert (resp.status, answer["code"]) == (409, "loopback_unavailable")


@pytest.mark.parametrize("body, rule", [(b, True) for b in _RULES] + [(b, False) for b in _OTHERS])
@pytest.mark.asyncio
async def test_a_rule_of_the_organization_met_at_the_swap_is_named(
    tmp_path, loopback_shape, body, rule  # noqa: F811
):
    service, begin, _, query = await _begin(tmp_path, _Company(token=(400, body)))
    page, result = await _approve(service, begin, query)
    if rule:
        # No code follows, so the tab names none.
        assert "sign you in" in page and "code shown there" not in page
        assert result == {"status": "error", "code": "organization_blocked"}
    else:
        assert "code shown there" in page
        assert result["code"] == "loopback_exchange_failed"
    assert TokenStore(tmp_path).resolve() is None
