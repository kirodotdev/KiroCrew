"""Local account sign-in: a username (or email) and a password.

Routes, on the public host, each refusing a request whose ``Origin`` is not
this server (a sign-in form on another site must not sign a browser in):

* ``POST /auth/password`` (form or JSON: ``username``, ``password``, ``next``)
  signs in. It exists while ``auth.local_login`` is on. Failures are limited per
  account and per client address (:class:`FailureLimiter`: five per account and
  twenty per address, an IPv6 address counted as its ``/64``, in fifteen
  minutes); a limited try answers 429 with ``Retry-After`` and is not checked at
  all, so the limit also stops guessing. Each try is counted before its password
  is checked off the event loop and given back when it succeeds, so a burst of
  parallel tries gets no more guesses than the same tries one by one.
  An unknown username, an account without a password and a wrong password give
  the same answer in the same time.
* ``POST /auth/password/link`` (JSON ``token``) names the account a one-time
  set-password link is for (``username``, the person's display ``name`` and
  ``email``), without spending it, so the page can greet them by name.
* ``POST /auth/password/set`` (JSON ``token``, ``password``) spends the link,
  sets the password under the policy, and signs the person in.

A successful sign-in is the same web session an identity provider's sign-in
makes (:func:`~kiro_crew.kirocrew_server.web_auth.complete_sign_in`), as provider
``local``. Every sign-in and refusal is an audit row.
"""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

from aiohttp import web

from kiro_crew.kirocrew_server.api_common import error_response
from kiro_crew.kirocrew_server.context import ServerContext, context_of
from kiro_crew.kirocrew_server.passwords import (
    MAX_PASSWORD_CHARS,
    FailureLimiter,
    PasswordPolicyError,
    address_key,
    hash_password,
    verify_password,
)
from kiro_crew.kirocrew_server.store import Member
from kiro_crew.kirocrew_server.store_accounts import LOCAL_PROVIDER, normalize_username
from kiro_crew.kirocrew_server.web_auth import (
    _audit,
    _page,
    complete_sign_in,
    safe_next,
    same_origin,
    wants_json,
)

EXTRA_KEY = "web_auth_local"
ACCOUNT_FAILURES = 5
ADDRESS_FAILURES = 20
FAILURE_WINDOW_SECONDS = 900
_MAX_FIELD_CHARS = 512
BAD_LOGIN = "That username and password do not match an account on this server."


class LocalLogin:
    """The failure limits of password sign-in; one per server."""

    def __init__(self, ctx: ServerContext) -> None:
        self.accounts = FailureLimiter(
            ctx.clock, limit=ACCOUNT_FAILURES, window_seconds=FAILURE_WINDOW_SECONDS
        )
        self.addresses = FailureLimiter(
            ctx.clock, limit=ADDRESS_FAILURES, window_seconds=FAILURE_WINDOW_SECONDS
        )


def _refusal(request: web.Request, status: int, code: str, message: str) -> web.Response:
    if wants_json(request):
        return error_response(status, code, message)
    return _page(status, "Sign-in refused", message)


async def _fields(request: web.Request) -> dict[str, str]:
    """The request's fields, from a form or a JSON object; strings only, bounded."""
    if request.content_type == "application/json":
        try:
            raw: Any = json.loads(await request.text())
        except ValueError:
            raw = None
        data = raw if isinstance(raw, dict) else {}
    else:
        data = dict(await request.post())
    return {
        k: v[: MAX_PASSWORD_CHARS + 1] if k == "password" else v.strip()[:_MAX_FIELD_CHARS]
        for k, v in data.items()
        if isinstance(v, str)
    }


async def password_login(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    if not ctx.config.auth.local_login:
        raise web.HTTPNotFound()
    if not same_origin(request, ctx.config):
        return _refusal(request, 403, "origin_mismatch", "Sign in from this server's own page.")
    limits: LocalLogin = ctx.extras[EXTRA_KEY]
    fields = await _fields(request)
    key = normalize_username(fields.get("username", ""))
    address = address_key(request.remote or "")
    wait = max(limits.addresses.retry_after(address), limits.accounts.retry_after(key))
    if wait:
        await _audit(ctx, "auth", "auth.refused", reason="rate_limited", provider=LOCAL_PROVIDER)
        response = _refusal(
            request, 429, "rate_limited", "Too many failed sign-ins. Wait a few minutes."
        )
        response.headers["Retry-After"] = str(max(1, math.ceil(wait)))
        return response
    # Counted before the first await, so every parallel try sees the ones before it.
    limits.addresses.fail(address)
    if key:
        limits.accounts.fail(key)
    record = await ctx.store.call(ctx.store.local_login_record, key)
    stored = record[1] if record is not None else ""
    ok = await asyncio.to_thread(verify_password, fields.get("password", ""), stored)
    member = await ctx.store.call(ctx.store.member, record[0]) if ok and record else None
    if not isinstance(member, Member):
        await _audit(ctx, "auth", "auth.refused", reason="bad_password", provider=LOCAL_PROVIDER)
        return _refusal(request, 401, "bad_credentials", BAD_LOGIN)
    limits.addresses.release(address)
    limits.accounts.clear(key)
    return await complete_sign_in(
        request,
        member,
        provider=LOCAL_PROVIDER,
        next_path=safe_next(fields.get("next") or None),
    )


async def link_account(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    if not same_origin(request, ctx.config):
        return error_response(403, "origin_mismatch", "Use this server's own page.")
    token = (await _fields(request)).get("token", "")
    account = await ctx.store.call(ctx.store.password_link_account, token) if token else None
    if account is None:
        return error_response(404, "link_expired", LINK_EXPIRED)
    member = await ctx.store.call(ctx.store.member, account.member_id)
    return web.json_response(
        {
            "username": account.username,
            "name": member.name if member is not None else "",
            "email": account.email,
        },
        headers={"Cache-Control": "no-store"},
    )


LINK_EXPIRED = "This link has expired or was already used. Ask an administrator for a new one."


async def set_password(request: web.Request) -> web.StreamResponse:
    ctx = context_of(request.app)
    if not same_origin(request, ctx.config):
        return error_response(403, "origin_mismatch", "Use this server's own page.")
    fields = await _fields(request)
    token = fields.get("token", "")
    try:
        password_hash = await asyncio.to_thread(hash_password, fields.get("password", ""))
    except PasswordPolicyError as exc:
        return error_response(400, "weak_password", str(exc))
    member_id = await ctx.store.call(ctx.store.use_password_link, token, password_hash)
    member = await ctx.store.call(ctx.store.member, member_id) if member_id else None
    if not isinstance(member, Member):
        return error_response(404, "link_expired", LINK_EXPIRED)
    await _audit(ctx, member, "auth.password_set", provider=LOCAL_PROVIDER)
    return await complete_sign_in(request, member, provider=LOCAL_PROVIDER, next_path="/")


def install(app: web.Application, ctx: ServerContext) -> None:
    ctx.extras[EXTRA_KEY] = LocalLogin(ctx)
    app.router.add_post("/auth/password", password_login)
    app.router.add_post("/auth/password/link", link_account)
    app.router.add_post("/auth/password/set", set_password)
