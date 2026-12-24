"""``/api/v1/admin``: members, runners and the audit log. Admins only.

An admin changes a member's role or status here; the store keeps the server from
losing its last active admin, and disabling a member ends their sessions at
once (their API tokens stop working because every request reads the status). A runner registration token is shown once,
with the command that registers a runner with it.
"""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    Page,
    call,
    ctx_of,
    encode_cursor,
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
from kiro_crew.kirocrew_server.pools.api import leases_of
from kiro_crew.kirocrew_server.pools.commands import cli_command, docker_command
from kiro_crew.kirocrew_server.store import (
    AUDIT_PAGE_MAX,
    MEMBER_STATUSES,
    ROLES,
    Member,
    Store,
)

DEFAULT_REGISTRATION_HOURS = 24
MAX_REGISTRATION_HOURS = 168
_LABEL_PATTERN = r"[a-z0-9][a-z0-9_.-]{0,62}"

UPDATE_MEMBER_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "At least one of role or status.",
    "properties": {
        "role": {"type": "string", "enum": list(ROLES)},
        "status": {"type": "string", "enum": list(MEMBER_STATUSES)},
    },
}
REGISTRATION_TOKEN_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "labels": {
            "type": "array",
            "maxItems": 32,
            "items": {"type": "string", "pattern": _LABEL_PATTERN},
            "description": "Labels every runner registered with this token carries.",
        },
        "expires_in_hours": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_REGISTRATION_HOURS,
        },
    },
}


def runner_command(public_url: str, token: str, *, labels: tuple[str, ...] = ()) -> str:
    """The ready-to-paste command that registers a runner with ``token``.

    It runs lease commands in the runner image (``pools.commands``), so the
    runner it registers can serve the static runners' pool's leases.
    """
    return cli_command(public_url, "--token", token, labels=labels)


# -- members ---------------------------------------------------------------------------


async def list_members(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    query = query_text(request, "q")
    page = read_page(request)
    members = await call(ctx, ctx.store.members, query=query, limit=-1)
    shown, cursor = paged(members, lambda m: (m.name.lower(), m.id), page)
    return json_ok({"members": [m.to_public() for m in shown], "next_cursor": cursor})


async def update_member(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    member_id = request.match_info.get("member_id", "")
    body = await read_body(request, UPDATE_MEMBER_BODY)
    if not body:
        raise ApiError(400, "invalid_request", "Change at least one of role or status.")
    target = (
        await call(ctx, ctx.store.member, member_id)
        if ids.MEMBER_ID_RE.fullmatch(member_id)
        else None
    )
    if target is None:
        raise not_found("member")
    updated: Member = target
    if "role" in body and body["role"] != target.role:
        updated = await call(ctx, ctx.store.set_member_role, target.id, body["role"])
        await call(ctx, ctx.audit, actor, "member.role", target.id, role=body["role"])
    if "status" in body and body["status"] != target.status:
        updated = await call(ctx, ctx.store.set_member_status, target.id, body["status"])
        await call(ctx, ctx.audit, actor, "member.status", target.id, status=body["status"])
        await leases_of(ctx).member_changed(target.id)
    return json_ok({"member": updated.to_public()})


# -- runners ---------------------------------------------------------------------------


async def delete_runner(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    runner_id = request.match_info.get("runner_id", "")
    deleted = ids.RUNNER_ID_RE.fullmatch(runner_id) and await call(
        ctx, ctx.store.delete_runner, runner_id
    )
    if not deleted:
        raise not_found("runner")
    await call(ctx, ctx.audit, actor, "runner.delete", runner_id)
    return no_content()


async def create_registration_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, REGISTRATION_TOKEN_BODY)
    labels = tuple(sorted(set(body.get("labels", []))))
    hours = body.get("expires_in_hours", DEFAULT_REGISTRATION_HOURS)
    token = await call(ctx, ctx.store.create_registration_token, actor.id, labels, hours * 3600)
    await call(ctx, ctx.audit, actor, "runner.registration_token", "", labels=list(labels))
    return json_ok(
        {
            "token": token,
            "labels": list(labels),
            "expires_at": ctx.clock() + hours * 3600,
            "command": runner_command(ctx.config.public_url, token, labels=labels),
            "docker_command": docker_command(
                ctx.config.public_url, "--token", token, labels=labels
            ),
        },
        created=True,
    )


# -- audit -----------------------------------------------------------------------------


def _label_of(store: Store, value: str, cache: dict[str, str]) -> Optional[str]:
    """A person's, runner's, pool's, group's or lease's name for an id the audit log holds, else None."""
    if value in cache:
        return cache[value]
    label: Optional[str] = None
    if ids.MEMBER_ID_RE.fullmatch(value):
        member = store.member(value)
        label = member.label if member is not None else None
    elif ids.RUNNER_ID_RE.fullmatch(value.removeprefix("runner:")):
        runner = store.runner(value.removeprefix("runner:"))
        label = runner.name if runner is not None else None
    elif ids.POOL_ID_RE.fullmatch(value):
        pool = store.pool(value)
        label = pool.name if pool is not None else None
    elif ids.MEMBER_GROUP_ID_RE.fullmatch(value):
        group = store.member_group(value)
        label = group.name if group is not None else None
    elif ids.LEASE_ID_RE.fullmatch(value):
        lease = store.runner_lease(value)
        label = (lease.label or None) if lease is not None else None
    if label is not None:
        cache[value] = label
    return label


def _audit_page_sync(
    store: Store,
    before: int,
    limit: int,
    target: str,
    actor: str,
    action: str,
    since: int = 0,
    until: int = 0,
) -> dict[str, Any]:
    entries = store.audit_entries(
        before_id=before,
        limit=limit,
        target=target,
        actor=actor,
        action_prefix=action,
        since=since,
        until=until,
    )
    labels: dict[str, str] = {}
    out = []
    for entry in entries:
        view = entry.to_public()
        view["actor_label"] = _label_of(store, entry.actor, labels) or entry.actor
        for value in (entry.target, *entry.detail.values()):
            if isinstance(value, str) and value:
                _label_of(store, value, labels)
        out.append(view)
    next_cursor = encode_cursor((entries[-1].id,)) if len(entries) == limit else None
    return {"entries": out, "next_cursor": next_cursor, "labels": labels}


def _audit_before(page: Page) -> int:
    """The id a page of the audit log starts below: newest first, so a cursor names the
    last id shown."""
    if page.after is None:
        return 0
    first = page.after[0]
    if len(page.after) != 1 or not isinstance(first, int) or first < 1:
        raise ApiError(400, "invalid_cursor", "cursor is not one for the audit log.")
    return first


async def audit_log(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    before = _audit_before(page)
    limit = min(page.limit, AUDIT_PAGE_MAX)
    target = query_text(request, "target")
    actor = query_text(request, "actor")
    action = query_text(request, "action")
    # A time window in epoch seconds, ``since <= at < until``; 0 leaves an end open.
    since = query_int(request, "since", 0, 0, 2**40)
    until = query_int(request, "until", 0, 0, 2**40)
    return json_ok(
        await call(
            ctx, _audit_page_sync, ctx.store, before, limit, target, actor, action, since, until
        )
    )
