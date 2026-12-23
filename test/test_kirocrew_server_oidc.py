"""Kiro Crew Server sign-in: OpenID Connect against a fake provider on loopback.

The provider (``kirocrew_server_helpers.FakeIdp``) serves discovery, a key set with an
RSA and a P-256 key, and a token endpoint that checks the PKCE verifier and the
redirect URI. Its ``https://idp.test`` names reach the loopback listener through
``LoopbackFetcher``, a seam only a test can set; the config still demands https.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from kirocrew_server_helpers import (
    CLIENT_ID,
    IDP_ISSUER,
    PUBLIC_URL,
    Browser,
    Clock,
    add_member,
    b64url,
    idp_running,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew.kirocrew_server import oidc
from kiro_crew.kirocrew_server.config import OidcProvider
from kiro_crew.kirocrew_server.oidc import (
    HttpFetcher,
    Identity,
    OidcClient,
    OidcError,
    admit,
    identity_from_claims,
    pkce_challenge,
)
from kiro_crew.kirocrew_server.web_auth import MAX_PENDING_PER_ADDRESS, PendingLogins, web_auth_of

REDIRECT = PUBLIC_URL + "/auth/callback"


def provider(**over: Any) -> OidcProvider:
    fields: dict[str, Any] = {
        "id": "corp",
        "name": "Corp",
        "issuer": IDP_ISSUER,
        "client_id": CLIENT_ID,
    }
    fields.update(over)
    return OidcProvider(**fields)


def client_for(fetcher: HttpFetcher, clock: Clock, **over: Any) -> OidcClient:
    return OidcClient(provider(**over), redirect_uri=REDIRECT, fetcher=fetcher, clock=clock)


# -- the client against the provider ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("alg", ["RS256", "ES256", "PS256"])
async def test_a_full_sign_in_verifies_each_supported_algorithm(alg: str) -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        params = {k: v[0] for k, v in parse_qs(urlsplit(started.url).query).items()}
        assert started.url.startswith(IDP_ISSUER + "/authorize?")
        assert params["code_challenge_method"] == "S256"
        assert params["code_challenge"] == pkce_challenge(started.verifier)
        assert params["redirect_uri"] == REDIRECT
        assert params["scope"] == "openid email profile"
        assert params["state"] == started.state and params["nonce"] == started.nonce
        code, _state = idp.authorize(started.url, alg=alg)
        identity = await client.complete(code, verifier=started.verifier, nonce=started.nonce)
    assert identity == Identity(
        subject="person-1",
        email="ada@corp.example",
        email_verified=True,
        name="Ada Lovelace",
        groups=("engineering",),
    )


@pytest.mark.asyncio
async def test_a_wrong_pkce_verifier_is_refused_by_the_provider() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        code, _ = idp.authorize(started.url)
        with pytest.raises(OidcError) as caught:
            await client.complete(code, verifier="x" * 64, nonce=started.nonce)
    assert caught.value.code == "token_exchange_failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claims, code",
    [
        ({"aud": "someone-else"}, "id_token_aud"),
        ({"aud": [CLIENT_ID, "other"]}, "id_token_azp"),
        ({"aud": [CLIENT_ID, "other"], "azp": "other"}, "id_token_azp"),
        ({"azp": "other"}, "id_token_azp"),
        ({"iss": "https://evil.test"}, "id_token_iss"),
        ({"exp": int(Clock().now) - 61}, "id_token_expired"),
        ({"iat": int(Clock().now) + 120}, "id_token_not_yet_valid"),
        ({"nbf": int(Clock().now) + 120}, "id_token_not_yet_valid"),
        ({"exp": "soon"}, "id_token_exp"),
        ({"sub": ""}, "id_token_sub"),
    ],
)
async def test_claims_that_fail_a_check_are_refused(claims: dict[str, Any], code: str) -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        grant, _ = idp.authorize(started.url, **claims)
        with pytest.raises(OidcError) as caught:
            await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    assert caught.value.code == code


@pytest.mark.asyncio
async def test_many_audiences_pass_when_azp_names_this_client() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        grant, _ = idp.authorize(started.url, aud=[CLIENT_ID, "other"], azp=CLIENT_ID)
        identity = await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    assert identity.subject == "person-1"


@pytest.mark.asyncio
async def test_expiry_inside_the_skew_still_passes() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        grant, _ = idp.authorize(started.url, exp=int(clock.now) - 30)
        identity = await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    assert identity.email == "ada@corp.example"


@pytest.mark.asyncio
async def test_a_nonce_from_another_sign_in_is_refused() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        token = idp.keys.sign(idp.claims("another-nonce"))
        grant, _ = idp.authorize(started.url, id_token=token)
        with pytest.raises(OidcError) as caught:
            await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    assert caught.value.code == "id_token_nonce"


def _forge(header: dict[str, Any], claims: dict[str, Any], signature: bytes = b"") -> str:
    def part(obj: dict[str, Any]) -> str:
        return b64url(json.dumps(obj).encode())

    return f"{part(header)}.{part(claims)}.{b64url(signature)}"


@pytest.mark.asyncio
@pytest.mark.parametrize("alg", ["none", "HS256", "RS512"])
async def test_unsupported_algorithms_are_refused_before_any_key_is_read(alg: str) -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        token = _forge({"alg": alg, "kid": "rsa-1"}, idp.claims("n"), b"sig")
        with pytest.raises(OidcError) as caught:
            await client.verify_id_token(token, nonce="n")
        assert idp.jwks_hits == 0
    assert caught.value.code == "id_token_alg"


@pytest.mark.asyncio
async def test_a_tampered_payload_fails_the_signature() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        good = idp.keys.sign(idp.claims("n"))
        head, _body, sig = good.split(".")
        evil = b64url(json.dumps(idp.claims("n", sub="admin")).encode())
        with pytest.raises(OidcError) as caught:
            await client.verify_id_token(f"{head}.{evil}.{sig}", nonce="n")
    assert caught.value.code == "id_token_signature"


@pytest.mark.asyncio
async def test_an_rsa_signature_is_not_accepted_as_an_ec_one() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        rsa_signed = idp.keys.sign(idp.claims("n"), alg="RS256")
        head, body, sig = rsa_signed.split(".")
        swapped = b64url(json.dumps({"alg": "ES256", "kid": "rsa-1"}).encode())
        with pytest.raises(OidcError) as caught:
            await client.verify_id_token(f"{swapped}.{body}.{sig}", nonce="n")
    assert caught.value.code == "id_token_unknown_key"


@pytest.mark.asyncio
async def test_an_unknown_kid_refreshes_the_key_set_at_most_once_a_minute() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        token = idp.keys.sign(idp.claims("n"), kid="rotated-away")
        for _ in range(3):
            with pytest.raises(OidcError) as caught:
                await client.verify_id_token(token, nonce="n")
            assert caught.value.code == "id_token_unknown_key"
        assert idp.jwks_hits == 1
        clock.now += oidc.JWKS_REFRESH_MIN_SECONDS
        with pytest.raises(OidcError):
            await client.verify_id_token(token, nonce="n")
        assert idp.jwks_hits == 2


@pytest.mark.asyncio
async def test_discovery_is_cached_and_must_name_the_configured_issuer() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        await client.start()
        await client.start()
        assert idp.discovery_hits == 1
        idp.issuer = "https://impostor.test"
        clock.now += oidc.METADATA_TTL_SECONDS
        with pytest.raises(OidcError) as caught:
            await client.start()
    assert caught.value.code == "discovery_issuer_mismatch"


@pytest.mark.asyncio
async def test_a_trailing_slash_on_the_published_issuer_still_matches() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        idp.issuer = IDP_ISSUER + "/"
        client = client_for(fetcher, clock)
        started = await client.start()
        grant, _ = idp.authorize(started.url)
        identity = await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    assert identity.subject == "person-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "methods, expect",
    [(None, "basic"), (["client_secret_basic"], "basic"), (["client_secret_post"], "post")],
)
async def test_the_client_secret_goes_where_the_provider_asks(
    methods: Any, expect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PC_TEST_OIDC_SECRET", "s3cr:et+/")
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        idp.auth_methods = methods
        client = client_for(fetcher, clock, client_secret="env:PC_TEST_OIDC_SECRET")
        started = await client.start()
        grant, _ = idp.authorize(started.url)
        await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    sent = idp.token_requests[-1]
    if expect == "basic":
        assert "client_secret" not in sent["form"]
        decoded = base64.b64decode(sent["authorization"].split(" ", 1)[1]).decode()
        assert decoded == "crews-client:s3cr%3Aet%2B%2F"
    else:
        assert sent["authorization"] == ""
        assert sent["form"]["client_secret"] == "s3cr:et+/"
    assert sent["form"]["client_id"] == CLIENT_ID


@pytest.mark.asyncio
async def test_a_public_client_sends_no_secret() -> None:
    clock = Clock()
    async with idp_running(clock) as (idp, fetcher):
        client = client_for(fetcher, clock)
        started = await client.start()
        grant, _ = idp.authorize(started.url)
        await client.complete(grant, verifier=started.verifier, nonce=started.nonce)
    sent = idp.token_requests[-1]
    assert sent["authorization"] == "" and "client_secret" not in sent["form"]


@pytest.mark.asyncio
async def test_the_default_fetcher_refuses_anything_but_https() -> None:
    fetcher = HttpFetcher()
    try:
        with pytest.raises(OidcError) as caught:
            await fetcher.get_json("http://127.0.0.1:1/.well-known/openid-configuration")
    finally:
        await fetcher.close()
    assert caught.value.code == "provider_url_refused"


# -- trust rules -----------------------------------------------------------------------


def test_identity_reads_names_groups_and_the_verified_flag() -> None:
    identity = identity_from_claims(
        {
            "sub": "s",
            "email": " Ada@Corp.Example ",
            "email_verified": "true",
            "given_name": "Ada",
            "family_name": "Lovelace",
            "roles": "engineering",
        },
        "roles",
    )
    assert identity.email == "ada@corp.example" and identity.email_verified
    assert identity.name == "Ada Lovelace"
    assert identity.groups == ("engineering",)


def test_an_email_without_a_verified_flag_is_a_label_only() -> None:
    identity = identity_from_claims({"sub": "s", "email": "ada@corp.example"}, "groups")
    assert identity.email == "ada@corp.example" and not identity.email_verified
    refused = admit(provider(allowed_domains=("corp.example",)), identity, ("ada@corp.example",))
    assert (refused.admitted, refused.reason) == (False, "email_unverified")
    admitted = admit(provider(), identity, ("ada@corp.example",))
    assert admitted.admitted and not admitted.admin


def test_groups_ignore_values_that_are_not_strings() -> None:
    identity = identity_from_claims({"sub": "s", "groups": ["a", 3, None, "a", "b\x00c"]}, "groups")
    assert identity.groups == ("a", "bc")


@pytest.mark.parametrize(
    "domains, groups, email, member_groups, admitted, reason",
    [
        ((), (), "x@any.example", (), True, ""),
        (("corp.example",), (), "x@corp.example", (), True, ""),
        (("corp.example",), (), "x@sub.corp.example", (), False, "domain_not_allowed"),
        (("corp.example",), (), "x@evilcorp.example", (), False, "domain_not_allowed"),
        ((), ("eng",), "x@any.example", ("eng", "ops"), True, ""),
        ((), ("eng",), "x@any.example", ("ops",), False, "group_not_allowed"),
        (("corp.example",), ("eng",), "x@corp.example", ("ops",), False, "group_not_allowed"),
    ],
)
def test_admission(
    domains: tuple[str, ...],
    groups: tuple[str, ...],
    email: str,
    member_groups: tuple[str, ...],
    admitted: bool,
    reason: str,
) -> None:
    identity = Identity("s", email, True, "X", member_groups)
    result = admit(provider(allowed_domains=domains, allowed_groups=groups), identity, ())
    assert (result.admitted, result.reason) == (admitted, reason)


def test_admins_by_verified_email_or_by_group() -> None:
    verified = Identity("s", "boss@corp.example", True, "B", ())
    unverified = Identity("s", "boss@corp.example", False, "B", ())
    in_group = Identity("s", "", False, "C", ("crew-admins",))
    p = provider(admin_groups=("crew-admins",))
    assert admit(p, verified, ("boss@corp.example",)).admin
    assert not admit(p, unverified, ("boss@corp.example",)).admin
    assert admit(p, in_group, ()).admin


# -- the whole sign-in through the server ----------------------------------------------


async def _start_login(browser: Browser, provider_id: str = "corp", next_path: str = "") -> str:
    params = {"provider": provider_id}
    if next_path:
        params["next"] = next_path
    status, _body, headers = await browser.get("/auth/login", params=params)
    assert status == 302
    assert headers["Cache-Control"] == "no-store"
    return str(headers["Location"])


def _auth(**provider_over: Any) -> dict[str, Any]:
    raw = raw_config()["auth"]
    raw["providers"][0].update(provider_over)
    return raw


@pytest.mark.asyncio
async def test_sign_in_end_to_end_lands_on_next_with_a_session(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        auth_url = await _start_login(browser, next_path="/crews?tab=mine")
        assert "pcs_login" in browser.cookies
        code, state = idp.authorize(auth_url)
        status, _body, headers = await browser.get(
            "/auth/callback", params={"code": code, "state": state}
        )
        assert status == 303 and headers["Location"] == "/crews?tab=mine"
        assert "pcs_session" in browser.cookies and "pcs_login" not in browser.cookies
        status, me, _ = await browser.get("/api/v1/me")
    assert status == 200
    assert me["member"]["email"] == "ada@corp.example"
    assert me["member"]["groups"] == ["engineering"]
    assert me["auth"] == "session" and me["csrf"]
    actions = [e.action for e in ctx.store.audit_entries()]
    assert "auth.sign_in" in actions


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_next", ["https://evil.test/", "//evil.test", "/\\evil", "x"])
async def test_next_never_leaves_the_server(tmp_path: Path, bad_next: str) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        code, state = idp.authorize(await _start_login(browser, next_path=bad_next))
        status, _b, headers = await browser.get(
            "/auth/callback", params={"code": code, "state": state}
        )
    assert status == 303 and headers["Location"] == "/"


@pytest.mark.asyncio
async def test_a_callback_with_another_state_is_refused_and_spends_the_login(
    tmp_path: Path,
) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        code, state = idp.authorize(await _start_login(browser))
        login_cookie = dict(browser.cookies)
        status, _b, _h = await browser.get(
            "/auth/callback", params={"code": code, "state": "forged"}
        )
        assert status == 400
        browser.cookies = login_cookie
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
        assert status == 400
        assert "pcs_session" not in browser.cookies
    reasons = [
        e.detail.get("reason") for e in ctx.store.audit_entries() if e.action == "auth.refused"
    ]
    assert reasons == ["login_expired", "state_mismatch"]


@pytest.mark.asyncio
async def test_a_callback_in_another_browser_is_refused(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        code, state = idp.authorize(await _start_login(Browser(client)))
        other = Browser(client)
        status, body, _ = await other.get("/auth/callback", params={"code": code, "state": state})
    assert status == 400 and "expired" in body


@dataclass(frozen=True)
class _Started:
    expires_at: float


def test_a_flood_of_started_sign_ins_displaces_only_itself() -> None:
    clock = Clock()
    table: PendingLogins[_Started] = PendingLogins(clock, limit=10, per_owner=4)
    mine = table.add(_Started(clock.now + 600), owner="198.51.100.7")
    for n in range(50):
        table.add(_Started(clock.now + 600), owner=f"203.0.113.{n % 3}")
    assert len(table) == 10
    assert table.pop(mine) is not None
    # One address keeps its own newest few, never more.
    flood = [table.add(_Started(clock.now + 600), owner="192.0.2.1") for _ in range(6)]
    assert [table.pop(k) is not None for k in flood] == [False, False, True, True, True, True]


@pytest.mark.asyncio
async def test_one_address_holds_a_bounded_number_of_started_sign_ins(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (_idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        for _ in range(MAX_PENDING_PER_ADDRESS + 5):
            await _start_login(browser)
        assert len(web_auth_of(client.server.app).pending) == MAX_PENDING_PER_ADDRESS


@pytest.mark.asyncio
async def test_a_login_expires_after_ten_minutes(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        code, state = idp.authorize(await _start_login(browser))
        clock.now += 601
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
    assert status == 400


@pytest.mark.asyncio
async def test_a_nonce_mismatch_through_the_server_is_refused(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        auth_url = await _start_login(browser)
        code, state = idp.authorize(auth_url, id_token=idp.keys.sign(idp.claims("stale")))
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
    assert status == 401
    assert ctx.store.member_count() == 0


@pytest.mark.asyncio
async def test_a_provider_error_is_refused_and_audited(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (_idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        await _start_login(browser)
        status, _b, _h = await browser.get("/auth/callback", params={"error": "access_denied"})
    assert status == 400
    refused = [e for e in ctx.store.audit_entries() if e.action == "auth.refused"]
    assert refused[0].detail == {
        "error": "access_denied",
        "provider": "corp",
        "reason": "provider_error",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_over, claims, reason",
    [
        ({"allowed_domains": ["corp.example"]}, {"email_verified": False}, "email_unverified"),
        ({"allowed_domains": ["other.example"]}, {}, "domain_not_allowed"),
        ({"allowed_groups": ["finance"]}, {}, "group_not_allowed"),
    ],
)
async def test_admission_refusals_create_no_member(
    tmp_path: Path, provider_over: dict[str, Any], claims: dict[str, Any], reason: str
) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock, auth=_auth(**provider_over))
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        code, state = idp.authorize(await _start_login(browser), **claims)
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
    assert status == 403
    assert ctx.store.member_count() == 0
    refused = [e for e in ctx.store.audit_entries() if e.action == "auth.refused"]
    assert refused[0].detail["reason"] == reason


@pytest.mark.asyncio
async def test_groups_admit_and_admin_groups_promote(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(
        tmp_path, clock, auth=_auth(allowed_groups=["engineering"], admin_groups=["crew-admins"])
    )
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        code, state = idp.authorize(
            await _start_login(browser), groups=["engineering", "crew-admins"]
        )
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
        assert status == 303
        _s, me, _h = await browser.get("/api/v1/me")
    assert me["member"]["role"] == "admin"


@pytest.mark.asyncio
async def test_the_admins_list_promotes_a_verified_email_only(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        unverified = Browser(client)
        code, state = idp.authorize(
            await _start_login(unverified),
            sub="p2",
            email="boss@corp.example",
            email_verified=False,
        )
        await unverified.get("/auth/callback", params={"code": code, "state": state})
        _s, me, _h = await unverified.get("/api/v1/me")
        assert me["member"]["role"] == "member"
        verified = Browser(client)
        code, state = idp.authorize(
            await _start_login(verified), sub="p3", email="boss@corp.example"
        )
        await verified.get("/auth/callback", params={"code": code, "state": state})
        _s, me, _h = await verified.get("/api/v1/me")
    assert me["member"]["role"] == "admin"


@pytest.mark.asyncio
async def test_a_disabled_member_cannot_sign_in(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    add_member(ctx, "boss@corp.example", admin=True)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        code, state = idp.authorize(await _start_login(browser))
        await browser.get("/auth/callback", params={"code": code, "state": state})
        _s, me, _h = await browser.get("/api/v1/me")
        ctx.store.set_member_status(me["member"]["id"], "disabled")
        code, state = idp.authorize(await _start_login(browser))
        status, _b, _h = await browser.get("/auth/callback", params={"code": code, "state": state})
        assert status == 403
        status, body, _h = await browser.get("/api/v1/me")
    assert status == 401 and body["error"]["code"] == "unauthenticated"


@pytest.mark.asyncio
async def test_signing_in_again_replaces_the_old_session(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with idp_running(clock) as (idp, fetcher), running(ctx, fetcher) as client:
        browser = Browser(client)
        for _ in range(2):
            code, state = idp.authorize(await _start_login(browser))
            await browser.get("/auth/callback", params={"code": code, "state": state})
            if _ == 0:
                first = browser.cookies["pcs_session"]
    assert ctx.store.web_session(first) is None
    assert ctx.store.web_session(browser.cookies["pcs_session"]) is not None


class _Unreachable(HttpFetcher):
    async def get_json(self, url: str) -> Any:
        raise OidcError("provider_unreachable")


@pytest.mark.asyncio
async def test_an_unknown_provider_and_an_unreachable_one(tmp_path: Path) -> None:
    clock = Clock()
    ctx = make_ctx(tmp_path, clock)
    async with running(ctx, _Unreachable()) as client:
        browser = Browser(client)
        status, _b, _h = await browser.get("/auth/login", params={"provider": "nope"})
        assert status == 404
        status, _b, _h = await browser.get("/auth/login", params={"provider": "corp"})
    assert status == 502
    refused = [e for e in ctx.store.audit_entries() if e.action == "auth.refused"]
    assert refused[0].detail["reason"] == "provider_unreachable"
