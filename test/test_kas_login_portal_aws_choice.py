"""The Kiro page answers a Google, GitHub or Work account sign-in with an AWS sign-in.

A person the page already knows can press Continue there. For an AWS Builder ID or
IAM Identity Center session the page then sends the browser back with that choice and
no code (``login_option`` ``builderid``, ``awsidc`` or ``internal``, the start URL in
``issuer_url``): the client runs that AWS sign-in itself. Kiro Crew finishes it in the
same tab, through the same AWS sign-in its Company SSO and Builder ID buttons use.

The listener is real, on an ephemeral loopback port. AWS and Kiro's profile hosts are
the scripted session from the Company SSO tests.
"""

from __future__ import annotations

import asyncio
import html
import urllib.parse

import pytest
from test_kas_login_company_browser import _RULES, COMMERCIAL, _arn, _Company
from test_kas_login_external_idp import _bind_ephemeral, _get, _poll_until_terminal, _portal_leg
from test_kas_login_loopback import loopback_shape  # noqa: F401 - a fixture

from kiro_crew.auth.login import portal
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import TokenStore

LISTENERS = ("external_idp", "google")


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}


async def _begin(tmp_path, aws, listener):
    service = KasLoginService(TokenStore(tmp_path), session=aws)
    begin = await service.begin_loopback(listener)
    return service, begin, _query(begin["auth_url"])["state"]


def _choice(state: str, option: str, **extra: str) -> dict[str, str]:
    leg = {"login_option": option, "state": state}
    if option != "builderid":
        leg["issuer_url"] = COMMERCIAL
    leg.update(extra)
    return leg


async def _hand_off(begin, state, option, aws, **extra):
    status, location = await _get(
        begin["port"], "/signin/callback", _choice(state, option, **extra)
    )
    assert status == 302, location
    aws.challenge = _query(location)["code_challenge"]
    return location, _query(location)


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.parametrize("option", ["internal", "awsidc"])
@pytest.mark.asyncio
async def test_a_company_choice_on_the_kiro_page_signs_in_at_aws(
    tmp_path, loopback_shape, listener, option  # noqa: F811
):
    aws = _Company({"us-east-1": ["Dev"]})
    service, begin, state = await _begin(tmp_path, aws, listener)
    location, aws_query = await _hand_off(begin, state, option, aws)

    assert location.startswith("https://oidc.us-east-1.amazonaws.com/authorize?")
    # A fresh state and PKCE pair for the AWS leg, never the Kiro page's.
    assert aws_query["state"] != state
    assert aws_query["redirect_uri"] == f"http://127.0.0.1:{begin['port']}/oauth/callback"
    assert "csec" not in location
    registered = next(body for url, body in aws.calls if url.endswith("/client/register"))
    assert registered["issuerUrl"] == COMMERCIAL

    status, page = await _get(
        begin["port"], "/oauth/callback", {"code": "good", "state": aws_query["state"]}
    )
    assert status == 200 and "company account is confirmed" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "Enterprise"}
    token = TokenStore(tmp_path).load("identity_center")
    assert token is not None
    assert (token.region, token.profile_arn) == ("us-east-1", _arn("us-east-1", "Dev"))
    assert token.extra["start_url"] == COMMERCIAL


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_a_builder_id_choice_on_the_kiro_page_signs_in_at_aws(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company()
    service, begin, state = await _begin(tmp_path, aws, listener)
    location, aws_query = await _hand_off(begin, state, "builderid", aws)
    assert location.startswith("https://oidc.us-east-1.amazonaws.com/authorize?")

    status, page = await _get(
        begin["port"], "/oauth/callback", {"code": "good", "state": aws_query["state"]}
    )
    assert status == 200 and "Login complete" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "BuilderId"}
    assert TokenStore(tmp_path).load("builder_id") is not None


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_a_choice_with_another_state_starts_nothing(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company()
    service, begin, state = await _begin(tmp_path, aws, listener)
    status, page = await _get(begin["port"], "/signin/callback", _choice("x" * 10, "internal"))
    assert status == 200 and "replaced by a newer one" in page
    assert aws.calls == []
    # This sign-in still waits for its own tab.
    assert (await service.poll_device(begin["login_id"]))["status"] == "pending"
    await service.cancel(begin["login_id"])


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.parametrize(
    "extra",
    [
        {"issuer_url": "http://insecure.example/start"},
        {"issuer_url": ""},
        {"idc_region": "not a region"},
        {"idc_region": "cn-north-1"},
    ],
)
@pytest.mark.asyncio
async def test_a_choice_whose_start_url_or_region_fails_the_checks_reaches_no_one(
    tmp_path, loopback_shape, listener, extra  # noqa: F811
):
    aws = _Company()
    service, begin, state = await _begin(tmp_path, aws, listener)
    status, page = await _get(begin["port"], "/signin/callback", _choice(state, "awsidc", **extra))
    assert status == 200 and "Login failed" in page and "code shown there" not in page
    # Neither AWS nor the browser saw the start URL.
    assert aws.calls == []
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "error"
    assert result["error"].startswith("AWS sign-in cannot open here: ")
    # The dashboard offers no code for the button first pressed.
    assert result["aws_choice"] is True


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_aws_refusing_the_client_fails_the_sign_in_with_its_reason(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company(register=(400, {"error": "invalid_request"}))
    service, begin, state = await _begin(tmp_path, aws, listener)
    status, page = await _get(begin["port"], "/signin/callback", _choice(state, "internal"))
    assert status == 200 and "Login failed" in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "error"
    assert result["error"].startswith("AWS sign-in cannot open here: ")
    assert result["aws_choice"] is True


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_an_organization_rule_met_at_the_hand_off_is_named(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company(register=(400, _RULES[0]))
    service, begin, state = await _begin(tmp_path, aws, listener)
    status, page = await _get(begin["port"], "/signin/callback", _choice(state, "internal"))
    assert status == 200 and html.escape(portal.NOT_SIGNED_IN_PAGE) in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "error", "code": "organization_blocked", "aws_choice": True}


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_only_the_aws_state_finishes_and_only_once(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company({"us-east-1": ["Dev"]})
    service, begin, state = await _begin(tmp_path, aws, listener)
    location, aws_query = await _hand_off(begin, state, "internal", aws)
    port = begin["port"]

    # The Kiro page's state cannot finish the AWS leg.
    status, page = await _get(port, "/oauth/callback", {"code": "good", "state": state})
    assert "replaced by a newer one" in page
    assert not any(url.endswith("/token") for url, _ in aws.calls)
    # The Kiro page sending the same choice again (its tab opened again) gets the same page.
    assert await _get(port, "/signin/callback", _choice(state, "internal")) == (302, location)

    finish = {"code": "good", "state": aws_query["state"]}
    assert "company account is confirmed" in (await _get(port, "/oauth/callback", finish))[1]
    assert "already finished" in (await _get(port, "/oauth/callback", finish))[1]
    assert sum(url.endswith("/token") for url, _ in aws.calls) == 1
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "Enterprise"}


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_a_cancel_after_the_hand_off_stores_nothing(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company({"us-east-1": ["Dev"]})
    service, begin, state = await _begin(tmp_path, aws, listener)
    _, aws_query = await _hand_off(begin, state, "internal", aws)
    await service.cancel(begin["login_id"])
    # A late tab after the cancel finds no listener, or a finished one; nothing is stored.
    try:
        await _get(begin["port"], "/oauth/callback", {"code": "good", "state": aws_query["state"]})
    except OSError:
        pass
    assert TokenStore(tmp_path).load("identity_center") is None
    assert not any(url.endswith("/token") for url, _ in aws.calls)


@pytest.mark.asyncio
async def test_a_code_on_the_work_account_first_leg_still_fails(
    tmp_path, loopback_shape  # noqa: F811
):
    aws = _Company()
    service, begin, state = await _begin(tmp_path, aws, "external_idp")
    leg = _portal_leg(state, code="c")
    assert (await _get(begin["port"], "/signin/callback", leg))[0] == 200
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result["status"] == "error"
    assert aws.calls == []


@pytest.mark.asyncio
async def test_a_google_code_is_still_exchanged_at_kiro(tmp_path, loopback_shape):  # noqa: F811
    tokens = {"accessToken": "at", "refreshToken": "rt", "profileArn": "arn:p", "expiresIn": 60}
    aws = _Company(token=(200, tokens))
    service, begin, state = await _begin(tmp_path, aws, "google")
    leg = {"login_option": "google", "code": "c", "state": state}
    assert (await _get(begin["port"], "/oauth/callback", leg))[0] == 200
    result = await _poll_until_terminal(service, begin["login_id"])
    assert result == {"status": "authorized", "provider": "Google"}
    assert not any("amazonaws.com" in url for url, _ in aws.calls)


@pytest.mark.parametrize("listener", LISTENERS)
@pytest.mark.asyncio
async def test_aws_refusing_the_code_stores_nothing(
    tmp_path, loopback_shape, listener  # noqa: F811
):
    aws = _Company({"us-east-1": ["Dev"]})
    service, begin, state = await _begin(tmp_path, aws, listener)
    _, aws_query = await _hand_off(begin, state, "internal", aws)
    finish = {"code": "bad", "state": aws_query["state"]}
    status, page = await _get(begin["port"], "/oauth/callback", finish)
    assert status == 200 and "Sign-in could not finish" in page
    assert "private words" not in page
    # A Google code would not finish the account picked here, so none is named.
    assert "code shown there" not in page
    result = await _poll_until_terminal(service, begin["login_id"])
    assert (result["status"], result["aws_choice"]) == ("error", True)
    assert TokenStore(tmp_path).load("identity_center") is None


@pytest.mark.asyncio
async def test_a_late_aws_callback_after_the_deadline_is_never_exchanged():
    sock, port = _bind_ephemeral()
    state = portal.generate_state()
    finished: list[dict] = []

    async def choice(_query):
        return "https://oidc.us-east-1.amazonaws.com/authorize", "aws-state"

    async def finish(callback):
        finished.append(callback)

    deadline = 3
    listener = portal.wait_for_callback(  # flake-ok: the listener's own deadline is under test
        sock, port, state, finish, timeout_secs=deadline, on_aws_choice=choice
    )
    task = asyncio.create_task(listener)
    status, _ = await _get(port, "/signin/callback", _choice(state, "internal"))
    assert status == 302
    with pytest.raises(portal.PortalTimeoutError):
        await task
    with pytest.raises(OSError):
        await _get(port, "/oauth/callback", {"code": "good", "state": "aws-state"})
    assert finished == []
