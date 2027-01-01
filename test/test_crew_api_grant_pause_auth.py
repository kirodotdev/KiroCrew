"""Token auth on a paused grant's credential: ``403 grant_paused`` on every app route.

The check is the last step of ``crew_api_auth.judge_app_credential``: a credential the
route would let in is refused when its grant is paused, except on
``PAUSED_SERVED_ROUTES``. These tests walk ``APP_SERVED_ROUTES``, so a route that joins
it is covered without a new test, and pin the order of the checks before it.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from test_crew_api_app_credential import (
    CHALLENGE,
    CLIENT,
    ISSUER,
    REDIRECT,
    VERIFIER,
    _answer,
    _assert_401,
    _assert_refused,
    _bearer,
    _error,
    _grant,
    _send,
)
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_github_commands import APP_A, _installed_token
from test_crew_api_github_commands import world as _world_fixture

from kiro_crew.apps.crew_api_grant import INSTALLED_ONLY_SCOPES, INSTALLED_SCOPES
from kiro_crew.dashboard import crew_api_auth, crew_api_scopes
from kiro_crew.dashboard import local_authorization as la

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
world = _world_fixture

ALL_SCOPES = " ".join(scope for scope in la.SCOPES if scope != la.BOTS_CHAT)
OWNER = "U_HOST_OWNER"


def _concrete(pattern: str, filler: str = "0123456789abcdef") -> str:
    """*pattern* with each ``{name}`` replaced by an id-shaped placeholder."""
    return re.sub(r"\{[^}]+\}", lambda m: f"x_{filler}", pattern)


def _entitled_grant(store: la.LocalAuthorization, clock, entitlements: tuple[str, ...]) -> dict:
    """The tokens of a grant holding ``ALL_SCOPES`` and the scope of each of
    *entitlements*, whose owner gave those entitlements."""
    entitled = [scope for scope, needs in la.ENTITLED_SCOPES.items() if needs in entitlements]
    ask = {
        "response_type": "code",
        "client_id": CLIENT,
        "client_name": "Notely",
        "redirect_uri": REDIRECT,
        "scope": " ".join([ALL_SCOPES, *entitled]),
        "entitlements": " ".join(entitlements),
        "state": "xyz",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(request_id, True, None, entitlements=list(entitlements), caller=OWNER)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(CLIENT, code, REDIRECT, VERIFIER, ISSUER)


def _pause(store: la.LocalAuthorization, grant_id: str) -> None:
    assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None


def test_the_routes_a_paused_grant_still_reaches_are_app_routes():
    assert crew_api_auth.PAUSED_SERVED_ROUTES <= crew_api_auth.APP_SERVED_ROUTES
    assert crew_api_auth.PAUSED_SERVED_ROUTES == frozenset({("GET", "/v1/crew/grant")})


#: The served routes whose entitlement only an installed App's grant holds, read from
#: the scope table: a local grant never reaches them, so each is paused below with an
#: installed App's grant instead.
INSTALLED_ONLY = sorted(
    key
    for key in crew_api_auth.APP_SERVED_ROUTES
    if set(crew_api_scopes.ROUTES[key].entitlements) & set(INSTALLED_ONLY_SCOPES.values())
)
#: The served routes only ``chats:write`` opens, which no grant can hold yet: a paused
#: grant is refused them for the scope first (``crew_api_app_chats``).
DARK = sorted(
    key
    for key in crew_api_auth.APP_SERVED_ROUTES
    if crew_api_scopes.ROUTES[key].scopes == frozenset({"chats:write"})
)
#: The served routes a local grant reaches.
LOCAL_SERVED = sorted(set(crew_api_auth.APP_SERVED_ROUTES) - set(INSTALLED_ONLY) - set(DARK))


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "pattern"), LOCAL_SERVED)
async def test_every_app_route_answers_grant_paused_while_paused_and_serves_after_resume(
    store, clock, audit, method, pattern
) -> None:
    # A route whose entitlement local authorization gives (the knowledge search) is
    # reached by a grant the owner gave that entitlement.
    needs = crew_api_scopes.ROUTES[method, pattern].entitlements
    tokens = (
        _entitled_grant(store, clock, needs) if needs else _grant(store, clock, scope=ALL_SCOPES)
    )
    headers = _bearer(tokens["access_token"])
    path = _concrete(pattern)

    # The route lets this credential in while the grant is active, so the pause is
    # what refuses it below.
    resp, _, ran = await _send(path=path, method=method, headers=headers)
    assert (resp.status, ran) == (200, True)

    _pause(store, tokens["grant_id"])
    audit.reset_mock()
    resp, _, ran = await _send(path=path, method=method, headers=headers)
    if (method, pattern) in crew_api_auth.PAUSED_SERVED_ROUTES:
        assert (resp.status, ran) == (200, True)
    else:
        assert ran is False
        assert resp.status == 403
        error = _error(resp)
        assert (error["type"], error["code"]) == ("permission_error", "grant_paused")
        # Signing in again cures no pause.
        assert "X-Auth-Required" not in resp.headers
        assert "WWW-Authenticate" not in resp.headers
        row = audit.log_api_access.call_args.kwargs
        assert (row["caller"], row["outcome"], row["error"]) == (
            f"app:{tokens['grant_id']}",
            "denied",
            "grant_paused",
        )

    assert store.resume(tokens["grant_id"], caller=OWNER) is not None
    resp, _, ran = await _send(path=path, method=method, headers=headers)
    assert (resp.status, ran) == (200, True)


@pytest.mark.asyncio
async def test_grant_paused_is_the_same_answer_whichever_resource_is_named(
    store, clock, audit
) -> None:
    """The refusal comes before any handler reads the path, so it says nothing about
    whether the named thing exists or whose it is."""
    tokens = _grant(store, clock, scope=ALL_SCOPES)
    _pause(store, tokens["grant_id"])
    sent = {**_bearer(tokens["access_token"]), "X-Request-Id": "req_same0001"}
    answers = []
    for filler in ("0123456789abcdef", "fedcba9876543210"):
        path = _concrete("/v1/crew/artifacts/{artifact_id}", filler)
        resp, _, ran = await _send(path=path, headers=sent)
        assert ran is False
        answers.append(_answer(resp))
    assert answers[0] == answers[1]
    assert answers[0][0] == 403


@pytest.mark.asyncio
async def test_a_paused_grant_on_an_owner_route_is_owner_only(store, clock, audit) -> None:
    tokens = _grant(store, clock, scope=ALL_SCOPES)
    _pause(store, tokens["grant_id"])
    for method, path in (
        ("GET", "/v1/crew/owner/grants"),
        ("POST", "/v1/crew/owner/grants/x_0123456789abcdef/resume"),
        ("PATCH", "/v1/crew/owner/grants/x_0123456789abcdef"),
    ):
        resp, _, ran = await _send(
            path=path, method=method, headers=_bearer(tokens["access_token"])
        )
        assert (resp.status, ran) == (403, False)
        assert _error(resp)["code"] == "owner_only"


@pytest.mark.asyncio
async def test_a_paused_grant_without_the_scope_is_insufficient_scope(store, clock) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    _pause(store, tokens["grant_id"])
    resp, _, ran = await _send(path="/v1/crew/artifacts", headers=_bearer(tokens["access_token"]))
    assert (resp.status, ran) == (403, False)
    assert _error(resp)["code"] == "insufficient_scope"


@pytest.mark.asyncio
async def test_a_forged_token_is_401_and_never_grant_paused(store, clock) -> None:
    tokens = _grant(store, clock)
    _pause(store, tokens["grant_id"])
    valid = tokens["access_token"]
    forged = valid[:-2] + ("AA" if valid[-2:] != "AA" else "BB")
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(forged))
    _assert_401(resp, ran)


@pytest.mark.asyncio
async def test_an_expired_token_of_a_paused_grant_is_401_invalid_token(store, clock) -> None:
    tokens = _grant(store, clock)
    _pause(store, tokens["grant_id"])
    clock.now += la.ACCESS_TTL_SECS + 1
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(tokens["access_token"]))
    _assert_refused(resp, ran, "invalid_token", "The access token has expired.")


@pytest.mark.asyncio
async def test_a_paused_grant_revoked_afterwards_is_401_token_revoked(store, clock) -> None:
    tokens = _grant(store, clock)
    _pause(store, tokens["grant_id"])
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER) is True
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(tokens["access_token"]))
    _assert_refused(resp, ran, "token_revoked", "The grant was revoked.")


@pytest.mark.asyncio
async def test_a_forwarded_paused_token_is_answered_exactly_as_a_forged_one(
    store, clock, audit
) -> None:
    tokens = _grant(store, clock)
    _pause(store, tokens["grant_id"])
    valid = tokens["access_token"]
    forged = valid[:-2] + ("AA" if valid[-2:] != "AA" else "BB")
    sent = {"X-Forwarded-For": "203.0.113.7", "X-Request-Id": "req_same0001"}
    answers = []
    for token in (valid, forged):
        resp, _, ran = await _send(path="/v1/models", headers={**_bearer(token), **sent})
        _assert_401(resp, ran)
        answers.append(_answer(resp))
    assert answers[0] == answers[1]
    assert audit.log_api_access.call_args.kwargs["error"] == "not-direct-local"


@pytest.mark.asyncio
async def test_a_refreshed_token_of_a_paused_grant_is_grant_paused_too(store, clock) -> None:
    tokens = _grant(store, clock)
    _pause(store, tokens["grant_id"])
    fresh = store.refresh(CLIENT, tokens["refresh_token"], "", ISSUER)
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(fresh["access_token"]))
    assert (resp.status, ran) == (403, False)
    assert _error(resp)["code"] == "grant_paused"
    # Resumed, the same token and the refresh token it came with work: no new consent.
    assert store.resume(tokens["grant_id"], caller=OWNER) is not None
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(fresh["access_token"]))
    assert (resp.status, ran) == (200, True)
    again = store.refresh(CLIENT, fresh["refresh_token"], "", ISSUER)
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(again["access_token"]))
    assert (resp.status, ran) == (200, True)


@pytest.mark.asyncio
async def test_a_paused_app_gives_up_its_grant_and_is_then_token_revoked(store, clock) -> None:
    tokens = _grant(store, clock)
    _pause(store, tokens["grant_id"])
    assert store.revoke_token(tokens["access_token"]) is True
    resp, _, ran = await _send(path="/v1/models", headers=_bearer(tokens["access_token"]))
    _assert_refused(resp, ran, "token_revoked", "The grant was revoked.")


def test_every_served_route_is_paused_by_one_of_the_two_tests() -> None:
    """A route a local grant cannot reach is covered by the installed-grant test."""
    assert set(LOCAL_SERVED) | set(INSTALLED_ONLY) | set(DARK) == set(
        crew_api_auth.APP_SERVED_ROUTES
    )
    assert not set(LOCAL_SERVED) & set(INSTALLED_ONLY)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "pattern"), INSTALLED_ONLY)
async def test_every_installed_only_route_answers_grant_paused_for_a_paused_installed_grant(
    store, clock, audit, world, method, pattern
) -> None:
    # The App declares every scope an installed grant may hold, so a new installed-only
    # route's scope is in its grant; a route this cannot reach fails the first check.
    world.manifests[APP_A]["crewApi"] = list(INSTALLED_SCOPES)
    token = _installed_token(store, APP_A)
    headers = _bearer(token)
    path = _concrete(pattern)
    resp, _, ran = await _send(path=path, method=method, headers=headers)
    assert (resp.status, ran) == (200, True)

    credential = store.verify(token)
    assert credential is not None
    _pause(store, credential.grant_id)
    resp, _, ran = await _send(path=path, method=method, headers=headers)
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "grant_paused")
