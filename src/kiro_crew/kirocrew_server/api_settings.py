"""``/api/v1/admin/settings``: the settings admins edit in the portal, and local accounts.

Admins only, and every write is CSRF-checked like any other API write. Sections
and their precedence over ``server.json`` are :mod:`~kiro_crew.kirocrew_server.settings`;
this module is their HTTP face:

* ``GET /admin/settings``: the sections (from the registry), where each one's
  value comes from, and the bootstrap values only ``server.json`` sets, which
  the portal shows read-only.
* ``GET/PUT/DELETE /admin/settings/{section}``: read one section, save it whole
  (validated by the config reader, applied live), or revert it to
  ``server.json``. Secrets are write-only: a read shows ``vault:<name>`` and the
  stored secret's hint, a write sends ``{"set": "..."}`` to store a new one.
* ``POST /admin/settings/sign_in/test``: try a provider before saving it, by
  fetching its OpenID Connect discovery document or its SAML metadata.
* ``/admin/settings/users``: local accounts. Creating one or resetting its
  password answers a one-time link (``<public_url>/set-password#token=...``,
  72 hours) for the admin to hand over; the server never chooses or shows a
  password.

Every change is an audit row with the acting admin.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import config as config_module
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ACCESS_ADMIN,
    PAGE_QUERY,
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    no_content,
    not_found,
    paged,
    read_body,
    read_page,
)
from kiro_crew.kirocrew_server.api_openapi import paged_list_of, ref, wrap
from kiro_crew.kirocrew_server.config import (
    ConfigError,
    OidcProvider,
    SamlProvider,
    ServerConfig,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.oidc import OidcError
from kiro_crew.kirocrew_server.passwords import (
    PasswordPolicyError,
    hash_password,
    verify_password,
)
from kiro_crew.kirocrew_server.settings import (
    SECTIONS,
    SECTIONS_BY_ID,
    SettingsError,
    file_document,
    merged_raw,
    settings_of,
)
from kiro_crew.kirocrew_server.store import ROLE_MEMBER, ROLES, Store, WebSession
from kiro_crew.kirocrew_server.store_accounts import (
    LOCAL_PROVIDER,
    PASSWORD_LINK_SECONDS,
    USERNAME_RE,
    valid_email,
)
from kiro_crew.kirocrew_server.web_auth import SESSION_KEY

#: The ``server.json`` values the portal shows but never edits.
BOOTSTRAP_KEYS = (
    "public_url",
    "listen",
    "tls",
    "trusted_proxies",
    "connect",
)

SAVE_SETTINGS_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["settings"],
    "additionalProperties": False,
    "properties": {
        "settings": {
            "type": "object",
            "additionalProperties": True,
            "description": (
                "The whole section. A secret field takes an env:/file: reference, the"
                ' vault:<name> a read showed, or {"set": "<secret>"} to store a new one.'
            ),
        }
    },
}
TEST_PROVIDER_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["provider"],
    "additionalProperties": False,
    "properties": {"provider": {"type": "object", "additionalProperties": True}},
}
CREATE_ACCOUNT_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["username"],
    "additionalProperties": False,
    "properties": {
        "username": {"type": "string", "pattern": USERNAME_RE.pattern, "x-trim": True},
        "email": {"type": "string", "maxLength": 254, "x-trim": True},
        "name": {"type": "string", "maxLength": 64, "x-trim": True},
        "role": {"type": "string", "enum": list(ROLES)},
    },
}
CHANGE_PASSWORD_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["current_password", "new_password"],
    "additionalProperties": False,
    "properties": {
        "current_password": {"type": "string", "maxLength": 256},
        "new_password": {"type": "string", "maxLength": 256},
    },
}


def _from_settings_error(exc: SettingsError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


def _section_id(request: web.Request) -> str:
    section_id = request.match_info.get("section", "")
    if section_id not in SECTIONS_BY_ID or not SECTIONS_BY_ID[section_id].is_config:
        raise not_found("settings section")
    return section_id


def _urls(config: ServerConfig) -> dict[str, str]:
    """The addresses an identity provider's admin registers, for the portal to show."""
    base = config.public_url
    return {
        "oidc_redirect_uri": base + "/auth/callback",
        "saml_acs_url": base + "/auth/saml/{id}/acs",
        "saml_metadata_url": base + "/auth/saml/{id}/metadata",
    }


#: What an unset number reads as, so the portal shows the value in force
#: instead of an empty field. Keyed by the setting's own name in any section.
_NUMBER_DEFAULTS: dict[str, int] = {
    "session_hours": config_module.DEFAULT_SESSION_HOURS,
    "clock_skew_seconds": config_module.DEFAULT_SAML_CLOCK_SKEW_SECONDS,
}


def _view(ctx: ServerContext, section_id: str) -> dict[str, Any]:
    view = settings_of(ctx).view(section_id)
    view["defaults"] = dict(_NUMBER_DEFAULTS)
    if section_id == "sign_in":
        view["urls"] = _urls(ctx.config)
        view["dev_login"] = ctx.config.auth.dev_login
    return view


async def list_sections(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    service = settings_of(ctx)
    saved = await call(ctx, ctx.store.saved_sections)
    sections = []
    for section in SECTIONS:
        out = section.to_public()
        if section.is_config:
            entry = saved.get(section.id)
            from_file = file_document(section, service.source) is not None
            out["source"] = "saved" if entry else "file" if from_file else "default"
            out["file_sets"] = from_file
            out["updated_at"] = entry.updated_at if entry else None
        sections.append(out)
    bootstrap = {k: service.source[k] for k in BOOTSTRAP_KEYS if k in service.source}
    bootstrap["public_url"] = ctx.config.public_url
    bootstrap["dev_login"] = ctx.config.auth.dev_login
    return json_ok({"sections": sections, "bootstrap": bootstrap})


async def get_section(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    section_id = _section_id(request)
    return json_ok({"section": await call(ctx, _view, ctx, section_id)})


async def save_section(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    section_id = _section_id(request)
    body = await read_body(request, SAVE_SETTINGS_BODY)
    try:
        config, changed = await call(
            ctx, settings_of(ctx).save, section_id, body["settings"], actor.id
        )
    except SettingsError as exc:
        raise _from_settings_error(exc) from None
    ctx.apply_config(config)
    await call(ctx, ctx.audit, actor, "settings.save", section_id, **changed)
    return json_ok({"section": await call(ctx, _view, ctx, section_id)})


async def revert_section(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    section_id = _section_id(request)
    try:
        config = await call(ctx, settings_of(ctx).revert, section_id)
    except SettingsError as exc:
        raise _from_settings_error(exc) from None
    ctx.apply_config(config)
    await call(ctx, ctx.audit, actor, "settings.revert", section_id)
    return no_content()


# -- trying a provider -------------------------------------------------------------------


def _candidate(ctx: ServerContext, raw: dict[str, Any]) -> Any:
    """``raw`` read as one provider by the config reader, alone in a copy of the config."""
    candidate = dict(raw)
    # Discovery and metadata need no client secret; leave it out rather than store it.
    candidate.pop("client_secret", None)
    service = settings_of(ctx)
    doc = {"providers": [candidate], "local_login": True}
    merged = merged_raw(service.source, {"sign_in": doc})
    from kiro_crew.kirocrew_server.config import parse_config

    try:
        return parse_config(merged, service.file_config.home).auth.providers[0]
    except ConfigError as exc:
        raise ApiError(400, "invalid_settings", str(exc)) from None


async def test_provider(request: web.Request) -> web.Response:
    from kiro_crew.kirocrew_server.oidc import OidcClient
    from kiro_crew.kirocrew_server.web_auth import web_auth_of

    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, TEST_PROVIDER_BODY)
    provider = await asyncio.to_thread(_candidate, ctx, body["provider"])
    auth = web_auth_of(request.app)
    detail: dict[str, Any]
    try:
        if isinstance(provider, OidcProvider):
            client = OidcClient(
                provider,
                redirect_uri=ctx.config.public_url + "/auth/callback",
                fetcher=auth.fetcher,
                clock=ctx.clock,
            )
            discovery = await client.discovery()
            detail = {
                "issuer": discovery.issuer,
                "authorization_endpoint": discovery.authorization_endpoint,
                "token_endpoint": discovery.token_endpoint,
            }
        else:
            assert isinstance(provider, SamlProvider)
            from kiro_crew.kirocrew_server.saml_metadata import SamlError
            from kiro_crew.kirocrew_server.web_auth_saml import SamlClient

            try:
                metadata = await SamlClient(provider, ctx, auth.fetcher).metadata()
            except SamlError as exc:
                raise OidcError(exc.code) from None
            detail = {
                "entity_id": metadata.entity_id,
                "sso_url": metadata.sso_url,
                "certificates": len(metadata.certificates),
            }
    except OidcError as exc:
        await call(ctx, ctx.audit, actor, "settings.test", provider.id, ok=False, code=exc.code)
        raise ApiError(
            502, "test_failed", f"The identity provider did not answer as expected ({exc.code})."
        ) from None
    await call(ctx, ctx.audit, actor, "settings.test", provider.id, ok=True)
    return json_ok({"ok": True, "type": provider.type, "detail": detail})


# -- local accounts ----------------------------------------------------------------------


def _link(ctx: ServerContext, token: str) -> dict[str, Any]:
    return {
        "link": f"{ctx.config.public_url}/set-password#token={token}",
        "expires_at": ctx.clock() + PASSWORD_LINK_SECONDS,
    }


def _accounts_sync(store: Store) -> list[dict[str, Any]]:
    out = []
    for account in store.local_accounts():
        member = store.member(account.member_id)
        view = account.to_public()
        view["member"] = member.to_public() if member else None
        out.append(view)
    return out


async def list_accounts(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    found = await call(ctx, _accounts_sync, ctx.store)
    shown, next_cursor = paged(found, lambda a: (a["username"], a["member_id"]), page)
    return json_ok(
        {
            "accounts": shown,
            "next_cursor": next_cursor,
            "local_login": ctx.config.auth.local_login,
        }
    )


async def create_account(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, CREATE_ACCOUNT_BODY)
    username = body["username"].lower()
    email = body.get("email", "").lower()
    if email and not valid_email(email):
        raise ApiError(400, "invalid_email", "That email address does not look right.")
    member, token = await call(
        ctx,
        ctx.store.create_local_account,
        username=username,
        email=email,
        name=body.get("name", "") or username,
        role=body.get("role", ROLE_MEMBER),
        actor=actor.id,
    )
    await call(ctx, ctx.audit, actor, "account.create", member.id, role=member.role)
    account = await call(ctx, ctx.store.local_account, member.id)
    view = account.to_public()
    view["member"] = member.to_public()
    return json_ok({"account": view, **_link(ctx, token)}, created=True)


async def reset_account(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    member_id = request.match_info.get("member_id", "")
    token: Optional[str] = (
        await call(ctx, ctx.store.reset_local_account, member_id)
        if ids.MEMBER_ID_RE.fullmatch(member_id)
        else None
    )
    if token is None:
        raise not_found("local account")
    await call(ctx, ctx.audit, actor, "account.reset", member_id)
    return json_ok(_link(ctx, token))


async def change_password(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, CHANGE_PASSWORD_BODY)
    if member.provider != LOCAL_PROVIDER:
        raise ApiError(409, "not_local", "Your password is kept by your identity provider.")
    record = await call(ctx, ctx.store.local_login_record, member.subject)
    stored = record[1] if record and record[0] == member.id else ""
    if not await asyncio.to_thread(verify_password, body["current_password"], stored):
        await call(ctx, ctx.audit, member, "auth.refused", member.id, reason="bad_password")
        raise ApiError(403, "bad_credentials", "Your current password is not right.")
    try:
        new_hash = await asyncio.to_thread(hash_password, body["new_password"])
    except PasswordPolicyError as exc:
        raise ApiError(400, "weak_password", str(exc)) from None
    session = request.get(SESSION_KEY)
    keep = session.csrf if isinstance(session, WebSession) else ""
    await call(ctx, ctx.store.change_local_password, member.id, new_hash, keep)
    await call(ctx, ctx.audit, member, "auth.password_changed", member.id)
    return no_content()


_SECTION_PATH = "/admin/settings/{section}"
_SECTION_VIEW = wrap("section", ref("SettingsSection"))
_ACCOUNT = ref("LocalAccount")
_LINK = {
    "link": {"type": "string", "format": "uri"},
    "expires_at": {"type": "number"},
}

#: The settings routes; :mod:`.api` appends them to its table. The fixed paths
#: come before ``{section}`` so the router matches them first.
ROUTES: list[Route] = [
    Route(
        "GET",
        "/admin/settings",
        list_sections,
        "listSettingsSections",
        "The settings sections, where each one's value comes from, and the server.json values",
        access=ACCESS_ADMIN,
        tag="settings",
        response={
            "type": "object",
            "properties": {
                "sections": {"type": "array", "items": {"type": "object"}},
                "bootstrap": {"type": "object"},
            },
        },
    ),
    Route(
        "GET",
        "/admin/settings/users",
        list_accounts,
        "listLocalAccounts",
        "Local accounts: people who sign in with a username and password",
        access=ACCESS_ADMIN,
        tag="settings",
        query=PAGE_QUERY,
        response=paged_list_of("accounts", "LocalAccount", local_login={"type": "boolean"}),
    ),
    Route(
        "POST",
        "/admin/settings/users",
        create_account,
        "createLocalAccount",
        "Create a local account; the answer holds the one-time link that sets its password",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="settings",
        body=CREATE_ACCOUNT_BODY,
        response={"type": "object", "properties": {"account": _ACCOUNT, **_LINK}},
        status=201,
    ),
    Route(
        "POST",
        "/admin/settings/users/{member_id}/reset",
        reset_account,
        "resetLocalAccount",
        "Clear a local account's password, end its sessions, and make a new one-time link",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="settings",
        response={"type": "object", "properties": _LINK},
    ),
    Route(
        "POST",
        "/admin/settings/sign_in/test",
        test_provider,
        "testSignInProvider",
        "Fetch a provider's OpenID Connect discovery or SAML metadata without saving it",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="settings",
        body=TEST_PROVIDER_BODY,
        response={
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "type": {"type": "string"},
                "detail": {"type": "object"},
            },
        },
    ),
    Route(
        "GET",
        _SECTION_PATH,
        get_section,
        "getSettingsSection",
        "One settings section; secrets show as their name and hint only",
        access=ACCESS_ADMIN,
        tag="settings",
        response=_SECTION_VIEW,
    ),
    Route(
        "PUT",
        _SECTION_PATH,
        save_section,
        "saveSettingsSection",
        "Save a whole section; it is validated like server.json and applies at once",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="settings",
        body=SAVE_SETTINGS_BODY,
        response=_SECTION_VIEW,
    ),
    Route(
        "DELETE",
        _SECTION_PATH,
        revert_section,
        "revertSettingsSection",
        "Drop a section's saved settings so server.json applies again",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="settings",
        status=204,
    ),
    Route(
        "POST",
        "/me/password",
        change_password,
        "changePassword",
        "Change the caller's own local account password",
        tag="account",
        body=CHANGE_PASSWORD_BODY,
        session_only=True,
        status=204,
    ),
]
