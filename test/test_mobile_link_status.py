"""``POST /api/auth/mobile-link/status``: has the phone opened this sign-in link yet?

The dashboard that shows a sign-in code polls this to take the code off screen
once it has been used. These tests pin what the read may say and to whom: one
bit, to the credential family that lent the link, and the same 404 to everyone
else -- the device that used it included.
"""

from __future__ import annotations

import json
import warnings
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _ok_handler,
    _session_token,
    clear_nonces,
)

from kiro_crew.dashboard.handlers import auth_mobile
from kiro_crew.dashboard.mobile_link_status import link_redeemed
from kiro_crew.dashboard.token_auth import (
    FAMILY_CLAIM,
    _b64url_decode,
    generate_token,
    token_auth_middleware,
    token_family,
)

_COOKIE = "mc_token_5476"
_REFRESH_COOKIE = "mc_refresh_5476"
_NOT_FOUND = (404, {"error": "not_found", "code": "not_found"})


def _claims(token: str) -> dict:
    return json.loads(_b64url_decode(token.split(".", 1)[0]))


async def _open(link_token: str, remote: str) -> web.Response:
    """Open *link_token* through the real middleware, as a browser at *remote*."""
    response = await token_auth_middleware()(
        _make_request(query={"token": link_token}, remote=remote), _ok_handler
    )
    assert response.status == 200
    return response


async def _sign_in(link_token: str, remote: str) -> str:
    """Open *link_token*; the session cookie the exchange sets."""
    return (await _open(link_token, remote)).cookies[_COOKIE].value


def _authenticated(request: web.Request, session_token: str, user: str, app: str) -> web.Request:
    """Publish what ``token_auth`` publishes for a request it admitted."""
    for key, value in (("user", user), ("app", app), ("auth_token", session_token)):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the middleware's keys are plain strings
            request[key] = value
    return request


def _status_request(
    session_token: str, body: object, *, user: str = "alice", app: str = ""
) -> web.Request:
    """A status request as the middleware hands it over, with a real body stream."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    request = make_mocked_request(
        "POST",
        "/api/auth/mobile-link/status",
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        payload=BodyStreamPayload(raw),
    )
    return _authenticated(request, session_token, user, app)


async def _status(request: web.Request, *, valid_origin: bool = True) -> tuple[int, dict]:
    with patch("kiro_crew.dashboard.handlers.auth_mobile.check_origin", return_value=valid_origin):
        response = await auth_mobile.api_auth_mobile_link_status(request)
    return response.status, json.loads(response.text)


async def _mint_link(session_token: str) -> str:
    """Mint a phone link the way the dashboard does, on *session_token*'s authority."""
    request = _authenticated(
        make_mocked_request("POST", "/api/auth/mobile-link"), session_token, "alice", ""
    )
    request.app["dashboard_url"] = "https://dashboard.example"
    with patch("kiro_crew.dashboard.handlers.auth_mobile.check_origin", return_value=True):
        response = await auth_mobile.api_auth_mobile_link(request)
    assert response.status == 200
    return json.loads(response.text)["url"].split("token=", 1)[1]


@pytest.mark.asyncio
async def test_the_laptop_learns_the_phone_signed_in_and_nobody_else_does() -> None:
    """The whole flow on the real exchange: mint, poll, phone signs in, poll again."""
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    link = await _mint_link(laptop)

    assert await _status(_status_request(laptop, {"token": link})) == (200, {"redeemed": False})

    phone = await _sign_in(link, "10.0.0.9")

    # One bit, and nothing about the device that used the link.
    assert await _status(_status_request(laptop, {"token": link})) == (200, {"redeemed": True})
    # The phone's own session descends from the link; it is not the lender.
    assert await _status(_status_request(phone, {"token": link})) == _NOT_FOUND
    # Another signed-in dashboard that holds the link token learns nothing either.
    other = await _sign_in(generate_token("alice"), "10.0.0.3")
    assert (await _status(_status_request(other, {"token": link})))[0] == 404


@pytest.mark.asyncio
async def test_the_minting_session_still_gets_its_answer_after_its_cookie_rotates() -> None:
    """A refresh mints a new access cookie in the same family; the poll must survive it."""
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    link = await _mint_link(laptop)
    rotated = _session_token("alice", extra={FAMILY_CLAIM: token_family(_claims(laptop))})
    assert rotated != laptop

    assert await _status(_status_request(rotated, {"token": link})) == (200, {"redeemed": False})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"token": "not-a-token"},
        {"token": 7},
        {},
        {"token": ""},
    ],
)
async def test_a_body_that_names_no_link_of_the_caller_is_not_found(body) -> None:
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")

    assert (await _status(_status_request(laptop, body)))[0] == 404


@pytest.mark.asyncio
async def test_a_link_with_a_forged_lender_is_not_found() -> None:
    """The lender is read from the SIGNED payload: rewriting it breaks the signature."""
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    other = await _sign_in(generate_token("alice"), "10.0.0.3")
    link = await _mint_link(other)
    payload, signature = link.split(".", 1)
    claims = _claims(link)
    claims["ancestors"] = token_family(_claims(laptop))
    from kiro_crew.dashboard.token_auth_tokens import _b64url_encode

    forged = f"{_b64url_encode(json.dumps(claims, separators=(',', ':')).encode())}.{signature}"

    assert await _status(_status_request(laptop, {"token": forged})) == _NOT_FOUND
    assert link_redeemed(forged, laptop) is None


@pytest.mark.asyncio
async def test_a_session_or_app_token_is_not_a_link() -> None:
    """Only a one-time link has a redeemed state; a session cookie's nonce on the
    denylist means it was logged out, which is not this route's to report."""
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    family = token_family(_claims(laptop))
    session = _session_token("alice", extra={"ancestors": family})
    app_link = generate_token("alice", app="notes", extra={"ancestors": family})

    assert link_redeemed(session, laptop) is None
    assert link_redeemed(app_link, laptop) is None
    # A link with no lender at all (minted outside a dashboard session).
    assert link_redeemed(generate_token("alice"), laptop) is None
    # A caller credential this gateway did not sign names no family.
    lent = generate_token("alice", extra={"ancestors": family})
    assert link_redeemed(lent, laptop) is False
    assert link_redeemed(lent, "") is None
    assert link_redeemed(lent, laptop.split(".", 1)[0] + ".forged") is None


@pytest.mark.asyncio
async def test_the_phones_refresh_token_is_not_a_link() -> None:
    """The phone's refresh token is signed with the same key and carries the laptop's
    family as its ancestor; it must not read as a link the laptop lent."""
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    phone = await _open(await _mint_link(laptop), "10.0.0.9")
    refresh = phone.cookies[_REFRESH_COOKIE].value
    assert _claims(refresh)["ancestors"].split(",")[0] == token_family(_claims(laptop))

    assert await _status(_status_request(laptop, {"token": refresh})) == _NOT_FOUND


@pytest.mark.asyncio
async def test_a_link_the_phone_lends_on_answers_the_phone_not_the_laptop() -> None:
    """Only the NEAREST ancestor is the lender: a grandchild link is the phone's."""
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    phone = await _sign_in(await _mint_link(laptop), "10.0.0.9")
    onward = await _mint_link(phone)

    assert await _status(_status_request(phone, {"token": onward})) == (200, {"redeemed": False})
    assert await _status(_status_request(laptop, {"token": onward})) == _NOT_FOUND


@pytest.mark.asyncio
async def test_a_second_browser_signed_in_from_the_same_link_shares_the_family() -> None:
    """The lender is a credential family, not one cookie: a second browser that
    opened the laptop's own sign-in link can ask about a link the first one lent,
    and only because it was handed that link in full."""
    original = generate_token("alice")
    laptop = await _sign_in(original, "10.0.0.2")
    second = await _sign_in(original, "10.0.0.2")
    assert second != laptop
    link = await _mint_link(laptop)

    assert await _status(_status_request(second, {"token": link})) == (200, {"redeemed": False})


@pytest.mark.asyncio
async def test_the_token_gate_refuses_a_caller_whose_only_credential_is_in_the_body() -> None:
    """The route is behind the token middleware like any other: a link in the BODY
    is the question, never a credential, so a caller with no session is refused
    before the handler runs."""
    link = generate_token("alice")
    reached: list[web.Request] = []

    async def handler(request: web.Request) -> web.Response:
        reached.append(request)
        return web.Response(text="OK")

    request = _make_request(path="/api/auth/mobile-link/status", method="POST", remote="10.0.0.7")
    request.json.return_value = {"token": link}
    response = await token_auth_middleware()(request, handler)

    assert response.status in (401, 403)
    assert reached == []


@pytest.mark.asyncio
async def test_the_read_is_refused_before_the_body_for_a_caller_it_does_not_serve() -> None:
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    link = await _mint_link(laptop)
    body = {"token": link}

    status, payload = await _status(_status_request(laptop, body), valid_origin=False)
    assert (status, payload["code"]) == (403, "bad_origin")
    status, payload = await _status(_status_request(laptop, body, user=""))
    assert (status, payload["code"]) == (401, "unauthenticated")
    status, payload = await _status(_status_request(laptop, body, app="notes"))
    assert (status, payload["code"]) == (403, "app_token_forbidden")
    # A caller that authenticated without a session token has no family to match.
    assert await _status(_status_request("", body)) == _NOT_FOUND
    # A body that is not a JSON object is refused as malformed, whatever it names.
    assert (await _status(_status_request(laptop, [link])))[0] == 400


@pytest.mark.asyncio
async def test_an_oversized_body_is_refused_unread() -> None:
    laptop = await _sign_in(generate_token("alice"), "10.0.0.2")
    big = json.dumps({"token": "x" * (auth_mobile._STATUS_BODY_MAX_BYTES + 1)}).encode()

    assert (await _status(_status_request(laptop, big)))[0] == 413
