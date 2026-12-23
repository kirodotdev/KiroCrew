"""Kiro Crew Server SAML 2.0 through the server, and the provider's config reader.

The sign-in runs the way a browser runs it: ``/auth/login`` redirects to the IdP,
the IdP's page posts the response to the ACS (cross-site, so the browser sends no
``SameSite=Lax`` cookie and an ``Origin`` of the IdP's), the ACS redirects to the
finish route, which the browser reaches with its cookies and where the session
starts.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

import pytest
from kirocrew_server_helpers import PUBLIC_URL, Browser, Clock, make_ctx, raw_config, running
from kirocrew_server_saml_helpers import (
    ACS_URL,
    IDP_ENTITY,
    METADATA_URL,
    PROVIDER_ID,
    SP_ENTITY,
    SSO_URL,
    SamlIdp,
    SigningKey,
    encode,
    metadata_host,
    parse_authn_request,
    saml_provider_raw,
)
from lxml import etree

from kiro_crew.kirocrew_server import config_saml
from kiro_crew.kirocrew_server.config import ConfigError, SamlProvider, parse_config
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.oidc import HttpFetcher

IDP_ORIGIN = "https://idp.saml.test"


def saml_ctx(tmp_path: Path, clock: Clock, idp: SamlIdp, **provider_over: Any) -> ServerContext:
    auth = raw_config()["auth"]
    auth["providers"] = [auth["providers"][0], saml_provider_raw(idp, **provider_over)]
    return make_ctx(tmp_path, clock, auth=auth)


async def start(browser: Browser, next_path: str = "") -> dict[str, str]:
    params = {"provider": PROVIDER_ID}
    if next_path:
        params["next"] = next_path
    status, _body, headers = await browser.get("/auth/login", params=params)
    assert status == 302, _body
    assert headers["Cache-Control"] == "no-store"
    return parse_authn_request(headers["Location"])


async def post_acs(browser: Browser, saml_response: str, relay_state: str) -> tuple[int, Any, Any]:
    """The IdP page's form post: cross-site, so no Lax cookie goes with it."""
    kept = dict(browser.cookies)
    browser.cookies.clear()
    try:
        return await browser.request(
            "POST",
            f"/auth/saml/{PROVIDER_ID}/acs",
            data={"SAMLResponse": saml_response, "RelayState": relay_state},
            headers={"Origin": IDP_ORIGIN},
        )
    finally:
        browser.cookies.update(kept)


async def sign_in(
    browser: Browser, idp: SamlIdp, next_path: str = "", **response_over: Any
) -> tuple[int, Any, Any]:
    request = await start(browser, next_path)
    response = idp.response(request["id"], **response_over)
    status, body, headers = await post_acs(browser, encode(response), request["relay_state"])
    if status != 303:
        return status, body, headers
    return await browser.get(headers["Location"])


# -- the whole sign-in -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_saml_sign_in_end_to_end(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        request = await start(browser, "/crews?tab=mine")
        assert request["acs"] == ACS_URL and request["issuer"] == SP_ENTITY
        assert request["destination"] == SSO_URL and request["app"] == "crews"
        assert "pcs_login" in browser.cookies
        response = encode(idp.response(request["id"]))
        status, _body, headers = await post_acs(browser, response, request["relay_state"])
        assert status == 303
        assert headers["Location"].startswith(f"/auth/saml/{PROVIDER_ID}/finish?done=")
        assert "pcs_session" not in browser.cookies
        status, _body, headers = await browser.get(headers["Location"])
        assert status == 303 and headers["Location"] == "/crews?tab=mine"
        assert "pcs_session" in browser.cookies and "pcs_login" not in browser.cookies
        status, me, _ = await browser.get("/api/v1/me")
        _, answer, _ = await browser.get("/api/v1/info")
        info = answer["server"]
    assert status == 200
    assert me["member"]["email"] == "ada@corp.example"
    assert me["member"]["provider"] == PROVIDER_ID
    assert me["member"]["groups"] == ["eng"]
    assert {"id": PROVIDER_ID, "name": "Okta"} in [
        {"id": p["id"], "name": p["name"]} for p in info["providers"]
    ]
    member = ctx.store.members()[0]
    assert (member.provider, member.issuer, member.subject) == (
        PROVIDER_ID,
        IDP_ENTITY,
        "person-1",
    )
    assert "auth.sign_in" in [e.action for e in ctx.store.audit_entries()]


@pytest.mark.asyncio
async def test_the_same_person_signs_in_again_as_the_same_member(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        first, second = Browser(client), Browser(client)
        assert (await sign_in(first, idp))[0] == 303
        assert (await sign_in(second, idp))[0] == 303
        _, me1, _ = await first.get("/api/v1/me")
        _, me2, _ = await second.get("/api/v1/me")
    assert me1["member"]["id"] == me2["member"]["id"]


@pytest.mark.asyncio
async def test_a_response_finished_in_another_browser_signs_nobody_in(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        attacker, victim = Browser(client), Browser(client)
        request = await start(attacker)
        await start(victim)
        status, _body, headers = await post_acs(
            victim, encode(idp.response(request["id"])), request["relay_state"]
        )
        assert status == 303
        status, body, _ = await victim.get(headers["Location"])
    assert status == 400 and "expired" in body
    assert "pcs_session" not in victim.cookies


@pytest.mark.asyncio
async def test_a_finish_handle_works_once(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        request = await start(browser)
        _, _, headers = await post_acs(
            browser, encode(idp.response(request["id"])), request["relay_state"]
        )
        login_cookie = dict(browser.cookies)
        assert (await browser.get(headers["Location"]))[0] == 303
        browser.cookies.update(login_cookie)
        status, _body, _ = await browser.get(headers["Location"])
    assert status == 400


@pytest.mark.asyncio
async def test_the_acs_refuses_an_unknown_or_spent_relay_state(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        request = await start(browser)
        response = encode(idp.response(request["id"]))
        unsolicited = await post_acs(browser, response, "")
        first = await post_acs(browser, response, request["relay_state"])
        again = await post_acs(browser, response, request["relay_state"])
    assert unsolicited[0] == 400
    assert first[0] == 303
    assert again[0] == 400


@pytest.mark.asyncio
async def test_a_login_expires_after_ten_minutes(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        request = await start(browser)
        clock.now += 601
        response = encode(idp.response(request["id"]))
        status, _body, _ = await post_acs(browser, response, request["relay_state"])
    assert status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over, code",
    [
        ({"audience": "https://other.example/sp"}, "audience_mismatch"),
        (
            {"key": SigningKey("evil.test"), "sign_response": True, "signed": False},
            "signature_invalid",
        ),
        ({"signed": False}, "unsigned"),
    ],
    ids=["audience", "wrong-key", "unsigned"],
)
async def test_bad_responses_are_refused_and_audited(
    tmp_path: Path, over: dict[str, Any], code: str
) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        status, body, _ = await sign_in(browser, idp, **over)
    assert status == 401 and "Sign-in refused" in body
    refusals = [e for e in ctx.store.audit_entries() if e.action == "auth.refused"]
    assert any(code in str(e.detail) for e in refusals), refusals


@pytest.mark.asyncio
async def test_a_response_to_another_sign_in_is_refused(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        first = await start(browser)
        second = await start(browser)
        response = encode(idp.response(first["id"]))
        status, _body, _ = await post_acs(browser, response, second["relay_state"])
    assert status == 401


@pytest.mark.asyncio
async def test_a_replayed_response_is_refused(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        request = await start(browser)
        assertion = idp.assertion(request["id"])
        first = encode(idp.response(request["id"], assertion=assertion))
        assert (await post_acs(browser, first, request["relay_state"]))[0] == 303
        # The same signed assertion again, in a new pending sign-in with the same id.
        state = ctx.extras["web_auth"].saml
        again = await start(browser)
        pending = state.pending.pop(again["relay_state"])
        relay = state.pending.add(replace(pending, request_id=request["id"]))
        status, body, _ = await post_acs(browser, first, relay)
    assert status == 401 and "already used" in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attributes, reason",
    [({}, "email_unverified"), ({"email": ["eve@evil.example"]}, "domain_not_allowed")],
)
async def test_admission_refusals_create_no_member(
    tmp_path: Path, attributes: dict[str, list[str]], reason: str
) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp, allowed_domains=["corp.example"])
    async with running(ctx) as client:
        browser = Browser(client)
        status, _body, _ = await sign_in(browser, idp, attributes=attributes)
    assert status == 403
    assert "pcs_session" not in browser.cookies
    assert any(reason in str(e.detail) for e in ctx.store.audit_entries())


@pytest.mark.asyncio
async def test_admin_groups_promote(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp, admin_groups=["eng"])
    async with running(ctx) as client:
        browser = Browser(client)
        assert (await sign_in(browser, idp))[0] == 303
        _, me, _ = await browser.get("/api/v1/me")
    assert me["member"]["role"] == "admin"


@pytest.mark.asyncio
async def test_sp_metadata_is_served(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    ctx = saml_ctx(tmp_path, clock, idp)
    async with running(ctx) as client:
        browser = Browser(client)
        status, body, headers = await browser.get(f"/auth/saml/{PROVIDER_ID}/metadata")
        missing, _, _ = await browser.get("/auth/saml/nope/metadata")
    assert status == 200 and headers["Content-Type"].startswith("application/samlmetadata+xml")
    root = etree.fromstring(body.encode())
    assert root.get("entityID") == SP_ENTITY
    assert ACS_URL in body
    assert missing == 404


@pytest.mark.asyncio
async def test_metadata_url_is_read_and_cached(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    async with metadata_host(idp) as fetcher:
        auth = raw_config()["auth"]
        auth["providers"] = [
            saml_provider_raw(
                idp,
                metadata_url=METADATA_URL,
                idp_entity_id=None,
                sso_url=None,
                idp_certificate=None,
                sp_entity_id="urn:crews:sp",
            )
        ]
        ctx = make_ctx(tmp_path, clock, auth=auth)
        async with running(ctx, fetcher) as client:
            browser = Browser(client)
            request = await start(browser)
            assert request["issuer"] == "urn:crews:sp"
            response = encode(idp.response(request["id"], audience="urn:crews:sp"))
            status, _body, headers = await post_acs(browser, response, request["relay_state"])
            assert status == 303
            assert (await browser.get(headers["Location"]))[0] == 303
    assert idp.metadata_hits == 1


class _Unreachable(HttpFetcher):
    async def get_bytes(self, url: str, *, accept: str) -> bytes:
        from kiro_crew.kirocrew_server.oidc import OidcError

        raise OidcError("provider_unreachable")


@pytest.mark.asyncio
async def test_an_unreachable_metadata_url_is_a_502(tmp_path: Path) -> None:
    clock = Clock()
    idp = SamlIdp(clock)
    auth = raw_config()["auth"]
    auth["providers"] = [
        saml_provider_raw(
            idp, metadata_url=METADATA_URL, idp_entity_id=None, sso_url=None, idp_certificate=None
        )
    ]
    ctx = make_ctx(tmp_path, clock, auth=auth)
    async with running(ctx, _Unreachable()) as client:
        status, _body, _ = await Browser(client).get("/auth/login")
    assert status == 502


@pytest.mark.asyncio
async def test_an_oidc_only_server_has_no_saml_routes(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        status, _body, _ = await Browser(client).get("/auth/saml/okta/metadata")
    assert status == 404
    assert ctx.extras["web_auth"].saml is None


# -- the config reader -----------------------------------------------------------------


def _parse(tmp_path: Path, provider: dict[str, Any]) -> Optional[SamlProvider]:
    auth = {"providers": [provider]}
    config = parse_config({"public_url": PUBLIC_URL, "auth": auth}, tmp_path)
    found = config.auth.providers[0]
    assert isinstance(found, SamlProvider)
    return found


def test_an_inline_provider_reads_with_defaults(tmp_path: Path) -> None:
    idp = SamlIdp(Clock())
    provider = _parse(tmp_path, saml_provider_raw(idp))
    assert provider is not None
    assert provider.idp_entity_id == IDP_ENTITY and provider.sso_url == SSO_URL
    assert provider.idp_certificates == (idp.signing.cert_pem,)
    assert provider.want_assertions_signed and provider.clock_skew_seconds == 120
    assert provider.sp_entity_id == ""


def test_a_certificate_file_and_a_metadata_file_are_read(tmp_path: Path) -> None:
    idp = SamlIdp(Clock())
    cert = tmp_path / "idp.pem"
    cert.write_text(idp.signing.cert_pem, encoding="utf-8")
    from_file = _parse(tmp_path, saml_provider_raw(idp, idp_certificate=f"file:{cert}"))
    assert from_file is not None and from_file.idp_certificates == (idp.signing.cert_pem,)
    meta = tmp_path / "idp.xml"
    meta.write_bytes(idp.metadata())
    from_meta = _parse(
        tmp_path,
        saml_provider_raw(
            idp, metadata_file=str(meta), idp_entity_id=None, sso_url=None, idp_certificate=None
        ),
    )
    assert from_meta is not None and from_meta.idp_entity_id == IDP_ENTITY
    assert from_meta.sso_url == SSO_URL


def test_oidc_providers_keep_working_with_or_without_a_type(tmp_path: Path) -> None:
    raw = raw_config()
    raw["auth"]["providers"][0]["type"] = "oidc"
    config = parse_config(raw, tmp_path)
    assert config.auth.providers[0].type == "oidc"


@pytest.mark.parametrize(
    "over, needle",
    [
        ({"type": "ldap"}, "type must be one of"),
        ({"metadata_url": METADATA_URL}, "exactly one of"),
        ({"sso_url": None, "idp_certificate": None}, "exactly one of"),
        ({"idp_entity_id": None}, "needs idp_entity_id"),
        ({"sso_url": "http://idp.example/sso"}, "sso_url must be https"),
        (
            {"idp_certificate": "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"},
            "idp_certificate",
        ),
        ({"idp_certificate": "file:/nonexistent/idp.pem"}, "unreadable"),
        (
            {"metadata_url": "http://idp.test/m", "sso_url": None, "idp_certificate": None},
            "must be an https:// URL",
        ),
        (
            {"metadata_file": "relative.xml", "sso_url": None, "idp_certificate": None},
            "absolute path",
        ),
        ({"clock_skew_seconds": 3600}, "clock_skew_seconds"),
        ({"want_assertions_signed": "yes"}, "true or false"),
        ({"client_id": "x"}, "unknown keys"),
        # A provider named like the server's own sign-ins could mint their member ids.
        ({"id": "local", "idp_entity_id": "local"}, "reserved"),
        ({"id": "dev"}, "reserved"),
    ],
)
def test_config_errors_name_the_field(tmp_path: Path, over: dict[str, Any], needle: str) -> None:
    idp = SamlIdp(Clock())
    with pytest.raises(ConfigError, match=needle):
        _parse(tmp_path, saml_provider_raw(idp, **over))


def test_a_metadata_file_that_is_not_metadata_fails_the_config(tmp_path: Path) -> None:
    idp = SamlIdp(Clock())
    bad = tmp_path / "bad.xml"
    bad.write_bytes(b"<html/>")
    raw = saml_provider_raw(
        idp, metadata_file=str(bad), idp_entity_id=None, sso_url=None, idp_certificate=None
    )
    with pytest.raises(ConfigError, match="metadata_file"):
        _parse(tmp_path, raw)


def test_a_saml_provider_without_the_extra_names_the_install_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_saml, "signxml_available", lambda: False)
    idp = SamlIdp(Clock())
    with pytest.raises(ConfigError) as info:
        _parse(tmp_path, saml_provider_raw(idp))
    assert "kirocrew-server-saml" in str(info.value)
    assert "pip install" in str(info.value) and "signxml" in str(info.value)
