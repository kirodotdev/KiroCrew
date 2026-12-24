"""Kiro Crew Server ``/api/v1/admin/settings``: each section through the API,
secrets kept write-only, saves applied live, reverts, the provider test, and who
may call it."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_helpers import (
    IDP_ISSUER,
    Browser,
    Clock,
    idp_running,
    make_ctx,
    raw_config,
    running,
)

from kiro_crew.kirocrew_server import api
from kiro_crew.kirocrew_server.config import DEFAULT_SESSION_HOURS, resolve_secret

ADMIN = "boss@corp.example"
SETTINGS = "/api/v1/admin/settings"
OKTA = {
    "id": "okta",
    "name": "Okta",
    "issuer": IDP_ISSUER,
    "client_id": "crews-client",
    "client_secret": {"set": "okta-client-secret-wxyz"},
    "allowed_domains": ["corp.example"],
}


async def put(browser: Browser, section: str, settings: Any) -> tuple[int, Any]:
    status, body, _ = await browser.request(
        "PUT", f"{SETTINGS}/{section}", json_body={"settings": settings}
    )
    return status, body["section"] if status == 200 else body


async def admin(client: Any) -> Browser:
    browser = Browser(client)
    await browser.dev_login(ADMIN)
    return browser


@pytest.mark.asyncio
async def test_the_section_list_names_every_section_and_the_bootstrap_values(
    tmp_path: Path,
) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        status, body, _ = await (await admin(client)).get(SETTINGS)
    assert status == 200
    ids = [s["id"] for s in body["sections"]]
    assert ids == ["sign_in", "users"]
    sign_in = body["sections"][0]
    assert sign_in["source"] == "file"
    assert body["bootstrap"]["public_url"] == ctx.config.public_url
    assert body["bootstrap"]["dev_login"] is True
    assert not {"crew_domain", "region"} & set(body["bootstrap"])


@pytest.mark.asyncio
async def test_adding_an_oidc_provider_shows_at_once_and_keeps_its_secret(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with idp_running(Clock()) as (_idp, fetcher):
        async with running(ctx, fetcher) as client:
            browser = await admin(client)
            status, answer, _ = await browser.get(f"{SETTINGS}/sign_in")
            view = answer["section"]
            assert view["definition"]["id"] == "sign_in"
            assert view["urls"]["oidc_redirect_uri"] == ctx.config.public_url + "/auth/callback"
            # An unset number shows the value in force, not an empty field.
            assert view["defaults"]["session_hours"] == DEFAULT_SESSION_HOURS
            providers = view["settings"]["providers"] + [copy.deepcopy(OKTA)]
            status, saved = await put(
                browser, "sign_in", {"providers": providers, "session_hours": 8}
            )
            assert status == 200, saved
            assert saved["source"] == "saved"
            secret_ref = "vault:sign_in.providers.okta.client_secret"
            assert saved["settings"]["providers"][1]["client_secret"] == secret_ref
            assert saved["secrets"][secret_ref[6:]]["hint"] == "wxyz"
            assert "okta-client-secret" not in repr(saved)
            _status, info, _ = await Browser(client).get("/api/v1/info")
            assert [p["id"] for p in info["server"]["providers"]] == ["corp", "okta"]
            okta = ctx.config.provider("okta")
            assert (
                okta is not None and resolve_secret(okta.client_secret) == "okta-client-secret-wxyz"
            )
            assert ctx.config.auth.session_hours == 8
            assert "okta" in ctx.extras["web_auth"].clients
            # Saving again with the reference keeps the stored secret.
            status, again = await put(browser, "sign_in", saved["settings"])
            assert status == 200 and again["secrets"] == saved["secrets"]
            status, _body, headers = await Browser(client).get("/auth/login?provider=okta")
            assert status == 302
    entries = [e for e in ctx.store.audit_entries() if e.action == "settings.save"]
    assert entries[-1].detail["secrets_set"] == ["sign_in.providers.okta.client_secret"]
    assert entries[-1].target == "sign_in"


@pytest.mark.asyncio
async def test_a_saml_provider_added_in_the_portal_serves_its_metadata(tmp_path: Path) -> None:
    pytest.importorskip("signxml")
    from kirocrew_server_saml_helpers import SamlIdp, saml_provider_raw

    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = await admin(client)
        assert (await Browser(client).get("/auth/saml/okta/metadata"))[0] == 404
        corp = raw_config()["auth"]["providers"]
        status, body = await put(
            browser, "sign_in", {"providers": corp + [saml_provider_raw(SamlIdp(Clock()))]}
        )
        assert status == 200, body
        status, metadata, _ = await Browser(client).get("/auth/saml/okta/metadata")
        assert status == 200 and "AssertionConsumerService" in metadata
        status, _b, headers = await Browser(client).get("/auth/login?provider=okta")
        assert status == 302 and "SAMLRequest=" in headers["Location"]


@pytest.mark.asyncio
async def test_a_bad_save_names_the_field_and_changes_nothing(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = await admin(client)
        status, body = await put(browser, "sign_in", {"session_hours": 1000})
        assert status == 400 and body["error"]["code"] == "invalid_settings"
        assert "auth.session_hours" in body["error"]["message"]
        status, body = await put(browser, "sign_in", {"dev_login": False})
        assert status == 400 and "unknown keys" in body["error"]["message"]
        status, body = await put(browser, "nope", {})
        assert status == 404
        status, body = await put(browser, "users", {})
        assert status == 404
    assert ctx.store.saved_sections() == {}


@pytest.mark.asyncio
async def test_a_save_applies_live_and_reverts(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = await admin(client)
        status, body = await put(browser, "sign_in", {"session_hours": 5})
        assert status == 200, body
        assert ctx.config.auth.session_hours == 5
        status, _b, _ = await browser.request("DELETE", f"{SETTINGS}/sign_in")
        assert status == 204
        _s, answer, _ = await browser.get(f"{SETTINGS}/sign_in")
        assert answer["section"]["source"] == "file"
        assert ctx.config.auth.session_hours != 5
        status, body, _ = await browser.request("DELETE", f"{SETTINGS}/sign_in")
        assert status == 409 and body["error"]["code"] == "not_saved"
    actions = [e.action for e in ctx.store.audit_entries()]
    assert "settings.revert" in actions


@pytest.mark.asyncio
async def test_an_unknown_section_is_not_found(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = await admin(client)
        status, _body, _ = await browser.get(f"{SETTINGS}/no_such")
        assert status == 404
        status, _body = await put(browser, "no_such", {})
        assert status == 404


@pytest.mark.asyncio
async def test_settings_are_for_admins_with_a_csrf_checked_session(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        member = Browser(client)
        await member.dev_login("someone@corp.example")
        status, body, _ = await member.get(SETTINGS)
        assert status == 403 and body["error"]["code"] == "forbidden"
        browser = await admin(client)
        browser.csrf = ""
        status, body = await put(browser, "sign_in", {"session_hours": 5})
        assert status == 403 and body["error"]["code"] == "csrf_failed"
        assert (await Browser(client).get(SETTINGS))[0] == 401


@pytest.mark.asyncio
async def test_turning_off_local_sign_in_is_refused_while_it_would_lock_admins_out(
    tmp_path: Path,
) -> None:
    raw = raw_config()
    raw["auth"] = {"providers": raw["auth"]["providers"]}
    from kiro_crew.kirocrew_server.passwords import hash_password

    ctx = make_ctx(tmp_path, Clock(), auth=raw["auth"])
    ctx.store.create_first_admin(
        username="root", email="", name="Root", password_hash=hash_password("correct horse battery")
    )
    async with running(ctx) as client:
        browser = Browser(client)
        status, body, _ = await browser.request(
            "POST",
            "/auth/password",
            json_body={"username": "root", "password": "correct horse battery"},
            headers={"Accept": "application/json"},
        )
        assert status == 200
        browser.csrf = body["csrf"]
        status, body = await put(
            browser, "sign_in", {"providers": raw["auth"]["providers"], "local_login": False}
        )
        assert status == 409 and body["error"]["code"] == "lockout"
        assert ctx.config.auth.local_login is True


@pytest.mark.asyncio
async def test_a_provider_can_be_tried_before_it_is_saved(tmp_path: Path) -> None:
    clock = Clock()
    async with idp_running(clock) as (_idp, fetcher):
        ctx = make_ctx(tmp_path, clock)
        async with running(ctx, fetcher) as client:
            browser = await admin(client)
            status, body, _ = await browser.post(
                f"{SETTINGS}/sign_in/test", {"provider": copy.deepcopy(OKTA)}
            )
            assert status == 200, body
            assert body["detail"]["issuer"] == IDP_ISSUER and body["type"] == "oidc"
            broken = {**OKTA, "issuer": "https://elsewhere.test"}
            status, body, _ = await browser.post(f"{SETTINGS}/sign_in/test", {"provider": broken})
            assert status == 502 and body["error"]["code"] == "test_failed"
            status, body, _ = await browser.post(
                f"{SETTINGS}/sign_in/test", {"provider": {"id": "x"}}
            )
            assert status == 400 and "client_id" in body["error"]["message"]
    assert ctx.store.vault_entries() == {}


@pytest.mark.asyncio
async def test_the_users_section_lists_local_accounts_with_their_members(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = await admin(client)
        status, made, _ = await browser.post(
            f"{SETTINGS}/users", {"username": "kim", "role": "admin", "name": "Kim"}
        )
        assert status == 201 and made["account"]["member"]["role"] == "admin"
        status, again, _ = await browser.post(f"{SETTINGS}/users", {"username": "kim"})
        assert status == 409 and again["error"]["code"] == "account_exists"
        status, listed, _ = await browser.get(f"{SETTINGS}/users")
        assert [a["username"] for a in listed["accounts"]] == ["kim"]
        assert listed["accounts"][0]["member"]["name"] == "Kim"
        assert (await browser.post(f"{SETTINGS}/users", {"username": "Bad Name"}))[0] == 400


def test_every_settings_route_is_in_the_document(tmp_path: Path) -> None:
    from kiro_crew.kirocrew_server.api_openapi import document

    ctx = make_ctx(tmp_path, Clock())
    doc = document(ctx.config, api.ROUTES)
    for path in (
        "/admin/settings",
        "/admin/settings/{section}",
        "/admin/settings/users",
        "/admin/settings/users/{member_id}/reset",
        "/admin/settings/sign_in/test",
        "/setup",
        "/me/password",
    ):
        assert path in doc["paths"], path
    assert doc["paths"]["/admin/settings/{section}"]["put"]["x-pcs-admin"] is True
    assert "SettingsSection" in doc["components"]["schemas"]


def test_every_admin_write_needs_a_browser_session() -> None:
    """A leaked admin token must not mint an account or settings that outlive it."""
    from kiro_crew.kirocrew_server.api_common import ACCESS_ADMIN

    writes = [r for r in api.ROUTES if r.access == ACCESS_ADMIN and r.method != "GET"]
    assert len(writes) >= 8
    assert [f"{r.method} {r.path}" for r in writes if not r.session_only] == []


@pytest.mark.asyncio
async def test_an_admin_token_cannot_make_an_admin_account(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path, Clock())
    async with running(ctx) as client:
        browser = await admin(client)
        status, made, _ = await browser.post("/api/v1/me/tokens", {"name": "leaked"})
        assert status == 201
        robot = Browser(client)
        robot.token = made["secret"]
        assert (await robot.get(f"{SETTINGS}/users"))[0] == 200
        status, body, _ = await robot.post(
            f"{SETTINGS}/users", {"username": "backdoor", "role": "admin"}
        )
        assert status == 403 and body["error"]["code"] == "session_required"
        status, body, _ = await robot.request(
            "PUT", f"{SETTINGS}/sign_in", json_body={"settings": {"admins": ["x@corp.example"]}}
        )
        assert status == 403 and body["error"]["code"] == "session_required"
    assert ctx.store.local_accounts() == []
