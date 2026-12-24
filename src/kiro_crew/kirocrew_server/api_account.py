"""The caller and the server: ``/info``, ``/me``, ``/directory``, ``/me/tokens``.

``GET /api/v1/info`` is the public call a sign-in page or an embedding console
needs before anyone signs in: the product's name, the sign-in providers,
whether password, developer sign-in and the hosted portal are on, and whether
the server still needs its first administrator. Nothing that decides
access is ever part of it.

A member API token (``pcs_pat_...``) is shown once, when it is made, and stored
as a digest only. Making one needs a browser session: a token that could mint
tokens would turn one leak into a permanent one.
"""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    auth_kind_of,
    call,
    ctx_of,
    json_ok,
    member_of,
    no_content,
    not_found,
    paged,
    query_int,
    query_text,
    read_body,
    read_page,
)
from kiro_crew.kirocrew_server.config import DEFAULT_PRODUCT_NAME, ServerConfig
from kiro_crew.kirocrew_server.store import Member, WebSession
from kiro_crew.kirocrew_server.web_auth import SESSION_KEY

API_VERSION = 1
MAX_TOKEN_DAYS = 365
DIRECTORY_LIMIT = 20

NAME_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 64,
    "x-trim": True,
    "description": "1 to 64 characters, no control characters.",
}

CREATE_TOKEN_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["name"],
    "additionalProperties": False,
    "properties": {
        "name": NAME_SCHEMA,
        "expires_in_days": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_TOKEN_DAYS,
            "description": "Days until the token stops working; it never expires when left out.",
        },
    },
}


def info_fields(config: ServerConfig) -> dict[str, Any]:
    """``/info`` without the setup state: what a client shows for this server."""
    return {
        "api_version": API_VERSION,
        "product_name": DEFAULT_PRODUCT_NAME,
        "public_url": config.public_url,
        "providers": [{"id": p.id, "name": p.name} for p in config.auth.providers],
        "dev_login": config.auth.dev_login,
        "local_login": config.auth.local_login,
    }


async def info(request: web.Request) -> web.Response:
    from kiro_crew.kirocrew_server.setup import state_of

    ctx = ctx_of(request)
    fields = info_fields(ctx.config)
    fields["setup_required"] = await state_of(ctx).needed(ctx)
    return json_ok({"server": fields})


async def me(request: web.Request) -> web.Response:
    member = member_of(request)
    session = request.get(SESSION_KEY)
    return json_ok(
        {
            "member": member.to_public(),
            "auth": auth_kind_of(request),
            "csrf": session.csrf if isinstance(session, WebSession) else None,
        }
    )


def person(member: Optional[Member], member_id: str = "") -> dict[str, Any]:
    """The public label of a member: never their provider, subject or groups.

    The email only when it is verified, so no one shows as a colleague by an
    address they only claimed.
    """
    if member is None:
        return {"id": member_id, "name": "", "email": ""}
    return {"id": member.id, "name": member.name, "email": member.verified_email}


async def directory(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    query = query_text(request, "q")
    limit = query_int(request, "limit", DIRECTORY_LIMIT, 1, 100)
    found = await call(
        ctx, ctx.store.members, query=query, limit=limit + 1, verified_email_only=True
    )
    people = [person(m) for m in found if m.is_active and m.id != member.id][:limit]
    groups = await call(ctx, ctx.store.groups, query=query, limit=limit)
    return json_ok({"members": people, "groups": groups})


# -- tokens ----------------------------------------------------------------------------


async def list_tokens(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    page = read_page(request)
    tokens = await call(ctx, ctx.store.api_tokens, member.id)
    shown, cursor = paged(tokens, lambda t: (t.created_at, t.id), page, descending=True)
    return json_ok({"tokens": [t.to_public() for t in shown], "next_cursor": cursor})


async def create_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, CREATE_TOKEN_BODY)
    days = body.get("expires_in_days")
    token, secret = await call(
        ctx, ctx.store.create_api_token, member.id, body["name"], ttl=days * 86400 if days else 0
    )
    await call(ctx, ctx.audit, member, "token.create", token.id, expires_in_days=days)
    return json_ok({"token": token.to_public(), "secret": secret}, created=True)


async def delete_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    token_id = request.match_info.get("token_id", "")
    deleted = ids.TOKEN_ID_RE.fullmatch(token_id) and await call(
        ctx, ctx.store.delete_api_token, member.id, token_id
    )
    if not deleted:
        raise not_found("token")
    await call(ctx, ctx.audit, member, "token.delete", token_id)
    return no_content()
