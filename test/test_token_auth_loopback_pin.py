"""The address pin treats the two loopback families as one peer for a direct request.

The gateway listens on ``127.0.0.1`` and on ``[::1]``, and ``localhost`` resolves to
both, so one local window's requests can arrive from either address. A session pinned
from one of them used to be refused as ``IP mismatch`` from the other. These tests pin
that a DIRECT loopback request (not forwarded, not SSM, no verified tailnet peer) is
keyed ``ip:127.0.0.1`` whichever family it came from, and that nothing else moved: a
non-loopback address keeps its own pin and a different one is still refused, a request
that carries a forwarding header keeps its raw address key, and a peer or address that
is not a plain loopback literal is never widened into one. A topic of the
``test_token_auth`` family; the identity pins are in ``test_token_auth_tailnet_pin.py``.
"""

from __future__ import annotations

import pytest
from multidict import CIMultiDict
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _ok_handler,
    clear_nonces,
)

from kiro_crew.dashboard import token_auth as _ta
from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware
from kiro_crew.shared_crew.contracts import SSM_REQUEST_KEY

LOOPBACK_PIN = "ip:127.0.0.1"
FORWARDED = {"X-Forwarded-For": "203.0.113.7"}


def _request(remote, *, query=None, cookies=None, forwarded=False):
    headers = CIMultiDict(FORWARDED) if forwarded else CIMultiDict()
    return _make_request(query=query, cookies=cookies, remote=remote, headers=headers)


async def _pin_session(mw, remote, *, forwarded=False) -> str:
    """Exchange a link token from *remote*; return the session cookie it pins."""
    link = generate_token("pinuser", ttl_seconds=300)
    resp = await mw(_request(remote, query={"token": link}, forwarded=forwarded), _ok_handler)
    assert resp.status == 200
    cookie = resp.cookies.get("mc_token_5476")
    assert cookie is not None
    return cookie.value


def _pin_of(cookie: str) -> str:
    return _ta._state._peer_bindings[_ta._token_pin_key(cookie)][0]


async def _present(mw, cookie, remote, *, forwarded=False):
    request = _request(remote, cookies={"mc_token_5476": cookie}, forwarded=forwarded)
    return await mw(request, _ok_handler)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bound_from", "presented_from"),
    [
        ("127.0.0.1", "::1"),
        ("::1", "127.0.0.1"),
        ("::ffff:127.0.0.1", "127.0.0.1"),
        ("::ffff:127.0.0.1", "::1"),
        ("127.0.0.1", "::ffff:127.0.0.1"),
    ],
)
async def test_a_direct_loopback_pin_admits_the_other_loopback_family(
    bound_from: str, presented_from: str
) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, bound_from)
    assert _pin_of(cookie) == LOOPBACK_PIN

    resp = await _present(mw, cookie, presented_from)

    assert resp.status == 200
    assert resp.text == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", ["127.0.0.1", "::1", "10.0.0.1"])
async def test_the_same_address_is_still_admitted(remote: str) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, remote)

    resp = await _present(mw, cookie, remote)

    assert resp.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("loopback", ["127.0.0.1", "::1"])
async def test_a_loopback_pin_refuses_a_non_loopback_address(loopback: str) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, loopback)

    resp = await _present(mw, cookie, "10.0.0.1")

    assert resp.status == 403
    assert b"IP mismatch" in resp.body


@pytest.mark.asyncio
@pytest.mark.parametrize("loopback", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
async def test_a_non_loopback_pin_refuses_every_loopback_spelling(loopback: str) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, "10.0.0.1")
    assert _pin_of(cookie) == "ip:10.0.0.1"

    resp = await _present(mw, cookie, loopback)

    assert resp.status == 403
    assert b"IP mismatch" in resp.body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bound_from", "presented_from"),
    [
        ("10.0.0.1", "10.0.0.2"),
        ("10.0.0.1", "::ffff:10.0.0.1"),
        ("2001:db8::1", "2001:db8::2"),
        ("127.0.0.2", "127.0.0.1"),
        ("127.0.0.1", "127.0.0.2"),
    ],
)
async def test_a_different_address_is_still_refused(bound_from: str, presented_from: str) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, bound_from)

    resp = await _present(mw, cookie, presented_from)

    assert resp.status == 403
    assert b"IP mismatch" in resp.body


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [None, "", "not-an-address", "::1%lo0"])
async def test_a_remote_that_is_no_plain_loopback_literal_is_never_taken_for_one(
    remote: str | None,
) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, "127.0.0.1")

    resp = await _present(mw, cookie, remote)

    assert resp.status == 403
    assert b"IP mismatch" in resp.body


@pytest.mark.asyncio
async def test_an_unreadable_remote_is_pinned_without_a_crash_and_matches_only_itself() -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, None)
    assert _pin_of(cookie) == "ip:unknown"

    assert (await _present(mw, cookie, None)).status == 200
    assert (await _present(mw, cookie, "127.0.0.1")).status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", ["127.0.0.1", "::1"])
async def test_a_forwarded_request_keeps_its_raw_address_key(remote: str) -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, remote, forwarded=True)
    assert _pin_of(cookie) == f"ip:{remote}"

    assert (await _present(mw, cookie, remote, forwarded=True)).status == 200


@pytest.mark.asyncio
async def test_a_forwarded_pin_on_one_family_is_not_met_by_the_other() -> None:
    mw = token_auth_middleware()
    cookie = await _pin_session(mw, "::1", forwarded=True)

    resp = await _present(mw, cookie, "127.0.0.1", forwarded=True)

    assert resp.status == 403
    assert b"IP mismatch" in resp.body


@pytest.mark.asyncio
async def test_an_ssm_request_keeps_its_raw_address_key() -> None:
    mw = token_auth_middleware()
    link = generate_token("ssmuser", ttl_seconds=300)
    request = _request("::1", query={"token": link})
    request.get = lambda key, default=None: True if key == SSM_REQUEST_KEY else default

    resp = await mw(request, _ok_handler)

    cookie = resp.cookies.get("mc_token_5476")
    assert cookie is not None
    assert _pin_of(cookie.value) == "ip:::1"
