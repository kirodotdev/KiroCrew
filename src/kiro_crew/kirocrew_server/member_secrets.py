"""Each member's secrets: what their chats on this server's runners start with.

A person keeps a GitHub token, an AWS profile, an environment variable or a file
here once, and every chat they run on a runner has it in place when its agent
starts, whichever computer they start it from (:mod:`.secret_kinds` says what
each kind becomes). Sealed with the server's secret box under
``member-secret:<member id>:<secret id>``; a read answers the fields that are
not secret and a hint of each one that is, never a value, to the member alone.

Routes, for the member themselves (a browser session or their API token, since
their desktop client and their chats manage them too):

* ``GET /api/v1/me/secrets``, a page of them by name.
* ``POST /api/v1/me/secrets`` ``{name, kind, fields, mount?}``.
* ``PATCH /api/v1/me/secrets/{id}`` ``{name?, fields?, mount?}``: ``fields``
  changes the ones it names and keeps the rest; an empty value clears one.
* ``DELETE /api/v1/me/secrets/{id}``.

With ``mount`` off a secret is kept and no chat gets it. Two mounted secrets may
not take the same place (``409 secret_conflict``).

:func:`for_lease` is what the session channel adds to the frames that start
harness work. Only a chat its member alone can open gets them: the agents of one
lease share a container and a user, so in a shared folder another person's agent
could read them.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any, Mapping, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import ids, secret_kinds
from kiro_crew.kirocrew_server.api_common import (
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
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.harness_sign_ins import box_of
from kiro_crew.kirocrew_server.secret_box import SecretBoxError
from kiro_crew.kirocrew_server.store_member_secrets import MemberSecret

logger = logging.getLogger(__name__)

MAX_SECRETS = 50
#: What one member's secrets may hold in all: every frame that starts work carries them.
MAX_TOTAL_CHARS = 256_000
MAX_NAME_CHARS = 64


def context_for(member_id: str, secret_id: str) -> str:
    return f"member-secret:{member_id}:{secret_id}"


def view(secret: MemberSecret) -> dict[str, Any]:
    return {
        "id": secret.id,
        "name": secret.name,
        "kind": secret.kind,
        "mount": secret.mount,
        "fields": dict(secret.fields),
        "hints": {name: hint or None for name, hint in secret.hints.items()},
        "available_as": secret_kinds.available_as(secret.kind, secret.fields),
        "created_at": secret.created_at,
        "updated_at": secret.updated_at,
    }


# -- changes (each runs under the store) ---------------------------------------------------


def _open(ctx: ServerContext, secret: MemberSecret) -> dict[str, str]:
    plain = json.loads(box_of(ctx).open(secret.sealed, context_for(secret.member_id, secret.id)))
    if not isinstance(plain, dict):
        raise ValueError("a sealed secret is an object")
    return {str(k): str(v) for k, v in plain.items()}


def _name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ApiError(400, "invalid_name", f"A name is 1 to {MAX_NAME_CHARS} characters.")
    return name


def _checked(kind: str, raw: Mapping[str, Any]) -> dict[str, str]:
    try:
        return secret_kinds.check_fields(kind, raw)
    except secret_kinds.SecretFieldError as exc:
        text = str(exc)
        raise ApiError(400, "invalid_fields", text[:1].upper() + text[1:] + ".") from None


def _with_fields(ctx: ServerContext, secret: MemberSecret, fields: dict[str, str]) -> MemberSecret:
    from kiro_crew.kirocrew_server.settings import secret_hint

    hidden = secret_kinds.secret_fields(secret.kind)
    try:
        sealed = box_of(ctx).seal(
            json.dumps(fields, sort_keys=True, ensure_ascii=False),
            context_for(secret.member_id, secret.id),
        )
    except SecretBoxError:
        raise ApiError(400, "invalid_fields", "This secret is too long.") from None
    return replace(
        secret,
        fields={k: v for k, v in fields.items() if k not in hidden},
        # A file's last characters are its closing brace, not a way to tell it apart.
        hints={
            k: "" if k == "content" else secret_hint(v) for k, v in fields.items() if k in hidden
        },
        sealed=sealed,
        size=sum(len(v) for v in fields.values()),
    )


def _save(ctx: ServerContext, secret: MemberSecret) -> MemberSecret:
    """Store ``secret`` once nothing else of the member's stands in its way."""
    others = [s for s in ctx.store.member_secrets(secret.member_id) if s.id != secret.id]
    if len(others) >= MAX_SECRETS:
        raise ApiError(409, "too_many_secrets", f"You can keep at most {MAX_SECRETS} secrets.")
    if sum(s.size for s in others) + secret.size > MAX_TOTAL_CHARS:
        raise ApiError(409, "too_many_secrets", "Your secrets hold too much text in all.")
    if any(s.name.casefold() == secret.name.casefold() for s in others):
        raise ApiError(409, "name_taken", f"You already have a secret named {secret.name}.")
    if secret.mount:
        mine = secret_kinds.claims(secret.kind, secret.fields)
        for other in others:
            if other.mount and secret_kinds.collides(
                mine, secret_kinds.claims(other.kind, other.fields)
            ):
                raise ApiError(
                    409,
                    "secret_conflict",
                    f"{other.name} already takes the same place. Turn it off first.",
                    {"secret_id": other.id},
                )
    ctx.store.put_member_secret(secret)
    return secret


def create(
    ctx: ServerContext, member_id: str, name: str, kind: str, raw: Mapping[str, Any], mount: bool
) -> MemberSecret:
    now = ctx.store.clock()
    blank = MemberSecret(
        id=ids.new_member_secret_id(),
        member_id=member_id,
        name=_name(name),
        kind=kind,
        mount=mount,
        fields={},
        hints={},
        sealed="",
        size=0,
        created_at=now,
        updated_at=now,
    )
    return _save(ctx, _with_fields(ctx, blank, _checked(kind, raw)))


def update(
    ctx: ServerContext, member_id: str, secret_id: str, body: Mapping[str, Any]
) -> Optional[MemberSecret]:
    secret = ctx.store.member_secret(member_id, secret_id)
    if secret is None:
        return None
    changed = replace(secret, updated_at=ctx.store.clock())
    if "name" in body:
        changed = replace(changed, name=_name(body["name"]))
    if "mount" in body:
        changed = replace(changed, mount=bool(body["mount"]))
    if body.get("fields"):
        try:
            kept = _open(ctx, secret)
        except (SecretBoxError, ValueError):
            # The server's key changed: only a whole new set of fields can replace it.
            kept = {}
        changed = _with_fields(ctx, changed, _checked(secret.kind, {**kept, **body["fields"]}))
    return _save(ctx, changed)


# -- what a chat gets ----------------------------------------------------------------------


def alone(ctx: ServerContext, lease: Any, member_id: str) -> bool:
    """Whether only ``member_id`` can run agents on ``lease``."""
    if lease.owner_id != member_id:
        return False
    folder = ctx.store.folder_for_lease(lease.id)
    return folder is None or (
        folder.owner_id == member_id and not ctx.store.folder_shares(folder.id)
    )


def for_lease(ctx: ServerContext, lease: Any, member_id: str) -> list[dict[str, Any]]:
    """The secrets ``member_id``'s agents get on ``lease`` (runs under the store).

    Empty on a lease someone else can also run agents on, which takes back what
    the runner had placed before it was shared.
    """
    member = ctx.store.member(member_id)
    if member is None or not member.is_active or not alone(ctx, lease, member_id):
        return []
    out = []
    for secret in ctx.store.member_secrets(member_id):
        if not secret.mount:
            continue
        try:
            fields = _open(ctx, secret)
        except (SecretBoxError, ValueError):
            logger.warning("secret %s does not open with this server's key", secret.id)
            continue
        out.append({"id": secret.id, "kind": secret.kind, "fields": fields})
    return out


def variables(given: list[dict[str, Any]]) -> set[str]:
    """The variables the ``env`` secrets among ``given`` (:func:`for_lease`) set."""
    return {str(s["fields"].get("variable")) for s in given if s["kind"] == "env"}


# -- routes --------------------------------------------------------------------------------

_FIELDS: dict[str, Any] = {
    "type": "object",
    "additionalProperties": {
        "type": "string",
        "maxLength": secret_kinds.MAX_FILE_CHARS,
        "x-multiline": True,
    },
    "maxProperties": 8,
    "description": "By kind: "
    + "; ".join(
        f"{kind}: " + ", ".join(s.name + ("" if s.required else "?") for s in specs)
        for kind, specs in secret_kinds.KINDS.items()
    )
    + ".",
}
_NAME: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": MAX_NAME_CHARS,
    "x-trim": True,
}
_MOUNT: dict[str, Any] = {
    "type": "boolean",
    "description": "Whether your chats on runners get it (the default); false only keeps it.",
}
CREATE_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "kind", "fields"],
    "properties": {
        "name": _NAME,
        "kind": {"type": "string", "enum": list(secret_kinds.KINDS)},
        "fields": _FIELDS,
        "mount": _MOUNT,
    },
}
PATCH_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"name": _NAME, "fields": _FIELDS, "mount": _MOUNT},
}


def _id(request: web.Request) -> str:
    secret_id = request.match_info["secret_id"]
    if not ids.MEMBER_SECRET_ID_RE.fullmatch(secret_id):
        raise not_found("secret")
    return secret_id


async def list_secrets(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    rows = await call(ctx, ctx.store.member_secrets, member_of(request).id)
    shown, cursor = paged(rows, lambda s: (s.name.casefold(), s.id), page)
    return json_ok({"secrets": [view(s) for s in shown], "next_cursor": cursor})


async def create_secret(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, CREATE_BODY)
    secret = await call(
        ctx,
        create,
        ctx,
        member.id,
        body["name"],
        body["kind"],
        body["fields"],
        body.get("mount", True),
    )
    await call(
        ctx, ctx.audit, member, "secret.create", secret.id, name=secret.name, kind=secret.kind
    )
    return json_ok({"secret": view(secret)}, created=True)


async def update_secret(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, PATCH_BODY)
    secret = await call(ctx, update, ctx, member.id, _id(request), body)
    if secret is None:
        raise not_found("secret")
    await call(
        ctx,
        ctx.audit,
        member,
        "secret.update",
        secret.id,
        name=secret.name,
        keys=sorted(body),
        fields=sorted(body.get("fields") or {}),
        mount=secret.mount,
    )
    return json_ok({"secret": view(secret)})


async def delete_secret(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    secret_id = _id(request)
    secret = await call(ctx, ctx.store.member_secret, member.id, secret_id)
    if secret is None:
        raise not_found("secret")
    await call(ctx, ctx.store.delete_member_secret, member.id, secret_id)
    await call(ctx, ctx.audit, member, "secret.delete", secret_id, name=secret.name)
    return no_content()


_PATH = "/me/secrets"
_SECRET = wrap("secret", ref("MemberSecret"))
ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_secrets,
        "listSecrets",
        "The secrets your chats on runners start with: never a value",
        query=PAGE_QUERY,
        response=paged_list_of("secrets", "MemberSecret"),
    ),
    Route(
        "POST",
        _PATH,
        create_secret,
        "createSecret",
        "Keep a GitHub token, an AWS profile, a variable or a file for your chats",
        body=CREATE_BODY,
        response=_SECRET,
        status=201,
    ),
    Route(
        "PATCH",
        _PATH + "/{secret_id}",
        update_secret,
        "updateSecret",
        "Rename a secret, change the fields named, or turn it on or off",
        body=PATCH_BODY,
        response=_SECRET,
    ),
    Route(
        "DELETE",
        _PATH + "/{secret_id}",
        delete_secret,
        "deleteSecret",
        "Forget a secret",
        status=204,
    ),
]

__all__ = [
    "MAX_SECRETS",
    "ROUTES",
    "alone",
    "context_for",
    "create",
    "for_lease",
    "update",
    "variables",
    "view",
]
