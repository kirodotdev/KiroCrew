"""The ``/api/v1`` routes for runner pools and leases.

Admins create pools, say who may use them, mint enrollment and scale tokens and
drain runners (``/admin/pools...``). A member lists the pools they may use, with
what their runners are and how long a lease typically waits (``/pools``), asks
where a lease would go (``/pools/preview``), and requests, holds, resumes and
releases their own leases (``/leases``). Rows join :data:`ROUTES`, which
:mod:`~kiro_crew.kirocrew_server.api` registers with the rest.
"""

from __future__ import annotations

import statistics
from typing import Any, Optional, Sequence

from aiohttp import web

from kiro_crew.connected_servers.lease_secret_contract import LEASE_SECRET_HEADER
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
    query_int,
    query_text,
    read_body,
    read_page,
)
from kiro_crew.kirocrew_server.api_openapi import list_of, paged_list_of, ref, wrap
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import (
    api_cloud,
    api_compute_groups,
    api_metrics,
    api_transfers,
    commands,
    compute_groups,
    model,
    session_channel,
)
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import TOKEN_NAME_PREFIX as CLOUD_TOKEN_PREFIX
from kiro_crew.kirocrew_server.pools.lease_access import SECRET_PARAMETER, lease_opened, owned_lease
from kiro_crew.kirocrew_server.pools.leases import (
    END_CANCELLED,
    MAX_COMMAND_CHARS,
    MAX_EXEC_SECONDS,
    ONLINE_SECONDS,
    LeaseError,
    LeaseService,
    Requested,
    admits,
    pool_settings,
)
from kiro_crew.kirocrew_server.pools.placement import plan, plan_balanced
from kiro_crew.kirocrew_server.pools.runner_routes import demand_of
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_LIVE,
    LEASE_STATES,
    LEASE_WAITING,
    TOKEN_ENROLL,
    TOKEN_KINDS,
    Pool,
    RunnerLease,
)
from kiro_crew.kirocrew_server.pools.transfers import MAX_COLLECT_PATHS
from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER, Member

LEASES_KEY = "kiro_crew.kirocrew_server.pools.leases"
DEFAULT_TOKEN_DAYS = 90
MAX_TOKEN_DAYS = 365
#: How far back the typical wait a pool shows reads.
TYPICAL_WAIT_SECONDS = 3600.0
DEFAULT_EXEC_SECONDS = 600
#: The longest one exec call holds the request open; past it, poll.
MAX_EXEC_WAIT = 55
_POOL_PATH = "/admin/pools/{pool_id}"
_LEASE_PATH = "/leases/{lease_id}"

_NAME = {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"^[^\x00-\x1f\x7f]+$"}
_MEMBERS = {
    "type": "array",
    "maxItems": 500,
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["type", "id"],
        "properties": {
            "type": {"type": "string", "enum": [GRANTEE_MEMBER, GRANTEE_GROUP]},
            "id": {"type": "string", "minLength": 1, "maxLength": 200},
        },
    },
    "description": "Members by id and groups by key (provider:group) who may use the pool.",
}
POOL_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {
        "name": _NAME,
        "settings": {
            "type": "object",
            "additionalProperties": True,
            "description": "Pool settings; see the RFC.",
        },
        "members": _MEMBERS,
    },
}
POOL_PATCH_BODY: dict[str, Any] = {**POOL_BODY, "required": []}
TOKEN_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind"],
    "properties": {
        "kind": {"type": "string", "enum": list(TOKEN_KINDS)},
        "name": {"type": "string", "maxLength": 64},
        "labels": {"type": "array", "maxItems": 32, "items": {"type": "string", "maxLength": 63}},
        "expires_in_days": {"type": "integer", "minimum": 1, "maximum": MAX_TOKEN_DAYS},
    },
}
_REQUIRES = {
    "type": "object",
    "additionalProperties": True,
    "description": "arch, os, cpu, memory_gb, gpu, labels, isolation.",
}
LEASE_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "pools"],
    "properties": {
        "kind": {"type": "string", "enum": ["workspace", "aux"]},
        "pools": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {"type": "string", "maxLength": 40},
            "description": "Pools or compute group choices (GET /pools ids) to try, in order.",
        },
        "requires": _REQUIRES,
        "hold_minutes": {"type": "integer", "minimum": 0, "maximum": model.MAX_HOLD_MINUTES},
        "idle_minutes": {
            "type": "integer",
            "minimum": 1,
            "maximum": model.MAX_IDLE_MINUTES,
            "description": "Release sooner once work stops; never later than the pool or group.",
        },
        "label": {"type": "string", "maxLength": 120},
        "parent_id": {"type": "string", "maxLength": 40},
        "fork_from": {
            "type": "string",
            "maxLength": 40,
            "description": "One of your active workspace leases on a cloud sandbox: start on a"
            " copy of that sandbox's disk, in that lease's pool, instead of an empty one."
            f" Send that lease's exec_secret as {LEASE_SECRET_HEADER}.",
        },
    },
}
PREVIEW_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["pools"],
    "properties": {"pools": LEASE_BODY["properties"]["pools"], "requires": _REQUIRES},
}
RELEASE_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hold": {
            "type": "boolean",
            "description": "Keep the runner for the lease's hold (default true).",
        }
    },
}
EXEC_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["command"],
    "properties": {
        "command": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_COMMAND_CHARS,
            "description": "A shell command, run in the lease's folder on its runner.",
        },
        "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": MAX_EXEC_SECONDS},
        "wait_seconds": {
            "type": "integer",
            "minimum": 0,
            "maximum": MAX_EXEC_WAIT,
            "description": "How long to wait for it to finish before answering 202.",
        },
        "upload_id": {
            "type": "string",
            "maxLength": 40,
            "description": "An upload of this lease to unpack into the folder first.",
        },
        "collect": {
            "type": "array",
            "maxItems": MAX_COLLECT_PATHS,
            "items": {"type": "string", "minLength": 1, "maxLength": 512},
            "description": "Paths in the folder to pack once it ends (GET .../collected).",
        },
    },
}
LEASE_PATCH_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hold_minutes": {
            "type": "integer",
            "minimum": 0,
            "maximum": model.MAX_HOLD_MINUTES,
            "description": "How long the lease keeps its runner once released, within the"
            " pool's maximum; from now when it is held.",
        },
        "label": {"type": "string", "maxLength": 120, "x-trim": True},
    },
}


def leases_of(ctx: ServerContext) -> LeaseService:
    service = ctx.extras.get(LEASES_KEY)
    if not isinstance(service, LeaseService):
        raise ApiError(503, "unavailable", "Runner pools are not running on this server.")
    return service


def _from_lease_error(exc: LeaseError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc), exc.extra)


def _settings(raw: object) -> dict[str, Any]:
    try:
        return model.parse_settings(raw).to_public()
    except model.PoolError as exc:
        raise ApiError(400, "invalid_settings", str(exc)) from None


def _members(raw: object) -> list[tuple[str, str]]:
    return [(str(m["type"]), str(m["id"])) for m in raw] if isinstance(raw, list) else []


# -- views --------------------------------------------------------------------------------


def _load_view(
    ctx: ServerContext, pool_ids: Sequence[str], runners: Sequence[Any], *, by_name: bool = False
) -> dict[str, Any]:
    """What ``runners`` of ``pool_ids`` have online and in use, what waits and how long.

    Each target is a distinct kind of runner online (``by_name``: each runner,
    as a member's own desktops are).
    """
    store = ctx.store
    now = ctx.clock()
    load = store.runner_lease_load()
    online = [r for r in runners if now - r.last_seen_at <= ONLINE_SECONDS]
    # A draining runner still holds what it runs, so it counts on both sides;
    # it takes nothing new, so it adds nothing to ``free``.
    capacity = sum(r.capacity for r in online)
    used = sum(load.get(r.id, 0) for r in online)
    counts = store.lease_counts()
    targets: dict[str, dict[str, Any]] = {}
    for runner in online:
        label = (runner.name if by_name else model.facts_label(runner.facts)) or "unknown"
        slot = targets.setdefault(
            label, {"label": label, "facts": runner.facts, "runners": 0, "free": 0}
        )
        slot["runners"] += 1
        if not runner.draining:
            slot["free"] += max(0, runner.capacity - load.get(runner.id, 0))
    wanted = set(pool_ids)
    waits = [w for p, _c, _k, w in store.waits_since(now - TYPICAL_WAIT_SECONDS) if p in wanted]
    return {
        "runners_online": len(online),
        "capacity": capacity,
        "in_use": used,
        "free": sum(int(t["free"]) for t in targets.values()),
        "waiting": store.waiting_on(wanted),
        "held": sum(counts.get(p, {}).get("held", 0) for p in wanted),
        "typical_wait_seconds": round(statistics.median(waits), 1) if waits else None,
        "targets": sorted(targets.values(), key=lambda t: str(t["label"])),
        "_online": online,
        "_load": load,
    }


def _rules_view(settings: model.PoolSettings) -> dict[str, Any]:
    return {
        "hold": {
            "minutes": settings.hold.minutes,
            "max_minutes": settings.hold.max_minutes,
            "per_person": settings.hold.per_person,
        },
        "requires": settings.requires.to_public(),
        "aux": {"enabled": settings.aux_enabled, "per_person": settings.aux_per_person},
        # Minutes a lease stays once work on it stops; 0 is never released for it.
        "idle_minutes": settings.idle_minutes,
    }


def _pool_view(
    ctx: ServerContext, pool: Pool, *, admin: bool, member: Optional[Member] = None
) -> dict[str, Any]:
    """A pool for the portal (runs under the store).

    A member's view counts only the runners that could take their lease: in the
    desktops' pool, their own desktops, each a target of its own name.
    """
    store = ctx.store
    settings = pool_settings(pool)
    desktops = pool.id == store.desktop_pool_id()
    runners = [
        r
        for r in store.runners()
        if r.pool_id == pool.id
        and r.status == "active"
        and (admin or not r.owner_id or (member is not None and r.owner_id == member.id))
    ]
    figures = _load_view(ctx, (pool.id,), runners, by_name=desktops)
    online, load = figures.pop("_online"), figures.pop("_load")
    view: dict[str, Any] = {
        "id": pool.id,
        "name": pool.name,
        # The pool every hand-registered runner serves (``static_pool``).
        "static": pool.id == store.static_pool_id(),
        # The pool members' own desktops serve (``desktop_pool``): work placed
        # here runs on the asking person's own computer.
        "desktop": desktops,
        **figures,
        **_rules_view(settings),
    }
    if admin:
        view["settings"] = settings.to_public()
        started_by = store.pool_cloud(pool.id)
        # Who starts its runners: a cloud sandbox provider, or null for runners that enroll.
        view["cloud_provider"] = started_by.provider if started_by else None
        view["members"] = [
            {"type": m.grantee_type, "id": m.grantee, "label": _grantee_label(ctx, m)}
            for m in store.pool_members(pool.id)
        ]
        view["runners"] = [
            {
                **r.to_public(),
                "online": r in online,
                "load": load.get(r.id, 0),
            }
            for r in runners
        ]
        found = demand_of(ctx, pool.id)
        view["demand"] = found.to_public() if found else None
        view["created_at"] = pool.created_at
    return view


def _grantee_label(ctx: ServerContext, grantee: Any) -> str:
    if grantee.grantee_type == GRANTEE_MEMBER:
        member = ctx.store.member(grantee.grantee)
        return member.label if member else grantee.grantee
    return str(grantee.grantee).split(":", 1)[-1]


def _lease_view(ctx: ServerContext, lease: RunnerLease) -> dict[str, Any]:
    store = ctx.store
    view = lease.to_public()
    pool = store.pool(lease.pool_id) if lease.pool_id else None
    runner = store.runner(lease.runner_id) if lease.runner_id else None
    view["pool_name"] = pool.name if pool else None
    view["runner_name"] = runner.name if runner else None
    view["runner_facts"] = runner.facts if runner else None
    fork = store.lease_fork(lease.id)
    view["forked_from"] = fork.source_lease_id if fork else None
    # A lease waiting for its copy waits on no runner of the pool's.
    view["availability"] = None if fork and fork.open else _availability(ctx, lease)
    return view


def _availability(ctx: ServerContext, lease: RunnerLease) -> Optional[dict[str, Any]]:
    """What a waiting lease waits on, so its asker can say so (runs under the store).

    Every pool it asked for, as its owner sees it, counting only the runners that
    could take it: not draining, and with the OS and architecture it requires.
    Then how many are free, whether a pool adds runners by itself, and the lease's
    place among the leases waiting on any of those pools, oldest first. ``None``
    once the lease is past waiting.
    """
    store = ctx.store
    if lease.state != LEASE_WAITING or not lease.pools:
        return None
    pools = [p for p in (store.pool(pid) for pid in lease.pools) if p is not None]
    if not pools:
        return None
    try:
        need: Optional[model.Requires] = model.parse_requires(lease.requires)
    except model.PoolError:
        need = None
    owner = lease.owner_id
    ids = {p.id for p in pools}
    runners = [
        r
        for r in store.runners()
        if r.pool_id in ids
        and r.status == "active"
        and not r.draining
        and (not r.owner_id or r.owner_id == owner)
        and (need is None or not need.missing(r.facts, r.labels))
    ]
    view = _load_view(ctx, tuple(ids), runners)
    mine = (lease.requested_at, lease.id)
    ahead = sum(
        1
        for other in store.runner_leases(states=(LEASE_WAITING,), limit=1000)
        if other.id != lease.id
        and ids.intersection(other.pools)
        and (other.requested_at, other.id) < mine
    )
    return {
        "pool": ", ".join(p.name for p in pools),
        "runners_online": view["runners_online"],
        "capacity": view["capacity"],
        "in_use": view["in_use"],
        "free": view["free"],
        "autoscales": any(bool(pool_settings(p).autoscale.max) for p in pools),
        "position": ahead + 1,
        "typical_wait_seconds": view["typical_wait_seconds"],
    }


# -- admin --------------------------------------------------------------------------------


async def list_pools_admin(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    pools = await call(ctx, ctx.store.pools)
    shown, cursor = paged(pools, lambda p: (p.name.lower(), p.id), page)
    views = [await call(ctx, _pool_view, ctx, p, admin=True) for p in shown]
    return json_ok({"pools": views, "next_cursor": cursor})


async def create_pool(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, POOL_BODY)
    settings = _settings(body.get("settings"))
    pool = await call(ctx, ctx.store.create_pool, body["name"].strip(), settings, actor.id)
    if "members" in body:
        await call(ctx, ctx.store.set_pool_members, pool.id, _members(body["members"]))
    await call(ctx, ctx.audit, actor, "pool.create", pool.id, name=pool.name)
    return json_ok({"pool": await call(ctx, _pool_view, ctx, pool, admin=True)}, created=True)


async def _pool(request: web.Request) -> Pool:
    ctx = ctx_of(request)
    pool_id = request.match_info["pool_id"]
    pool = await call(ctx, ctx.store.pool, pool_id) if ids.POOL_ID_RE.fullmatch(pool_id) else None
    if pool is None:
        raise not_found("pool")
    return pool


async def get_pool_admin(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    pool = await _pool(request)
    return json_ok({"pool": await call(ctx, _pool_view, ctx, pool, admin=True)})


async def update_pool(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    pool = await _pool(request)
    body = await read_body(request, POOL_PATCH_BODY)
    settings = _settings(body["settings"]) if "settings" in body else None
    name = body["name"].strip() if "name" in body else None
    updated = await call(ctx, ctx.store.update_pool, pool.id, name=name, settings=settings)
    if "members" in body:
        await call(ctx, ctx.store.set_pool_members, pool.id, _members(body["members"]))
    await call(ctx, ctx.audit, actor, "pool.update", pool.id, keys=sorted(body))
    leases_of(ctx).wake()
    return json_ok({"pool": await call(ctx, _pool_view, ctx, updated or pool, admin=True)})


async def delete_pool(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    pool = await _pool(request)
    await call(ctx, ctx.store.delete_pool, pool.id)
    await call(ctx, ctx.audit, actor, "pool.delete", pool.id, name=pool.name)
    return no_content()


def enroll_command(public_url: str, token: str, pool: Pool) -> str:
    """The ready-to-paste command that enrolls a runner into ``pool``."""
    ephemeral = pool_settings(pool).isolation == model.ISOLATION_EPHEMERAL
    return commands.cli_command(public_url, "--enrollment-token", token, ephemeral=ephemeral)


def enroll_docker_command(public_url: str, token: str, pool: Pool) -> str:
    """The same, as a ``docker run`` of the runner image."""
    ephemeral = pool_settings(pool).isolation == model.ISOLATION_EPHEMERAL
    return commands.docker_command(public_url, "--enrollment-token", token, ephemeral=ephemeral)


def scaler_command(public_url: str, token: str, pool: Pool) -> str:
    """The command that scales an ECS service of ``pool``'s runners; the two ECS names are placeholders."""
    return commands.scaler_commands(public_url, token, pool.id)["ecs"]


async def list_tokens(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    pool = await _pool(request)
    tokens = await call(ctx, ctx.store.pool_tokens, pool.id)
    now = ctx.clock()
    # A cloud sandbox's one-use token belongs to that sandbox, not to the admin:
    # the sandbox loop mints and revokes it, and its audit rows record it.
    shown = [t for t in tokens if not t.name.startswith(CLOUD_TOKEN_PREFIX)]
    return json_ok({"tokens": [t.to_public(now) for t in shown]})


async def create_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    pool = await _pool(request)
    if pool.id == await call(ctx, ctx.store.desktop_pool_id):
        # A runner enrolled here would be no one's desktop, so every member's
        # "my desktop" work could land on it.
        raise ApiError(
            400,
            "fixed_pool",
            "Members' desktops join this pool when they connect; it takes no runner token.",
        )
    body = await read_body(request, TOKEN_BODY)
    labels = tuple(sorted({str(x).strip().lower() for x in body.get("labels", []) if x}))
    try:
        model.parse_requires({"labels": list(labels)})
    except model.PoolError as exc:
        raise ApiError(400, "invalid_labels", str(exc)) from None
    days = body.get("expires_in_days", DEFAULT_TOKEN_DAYS)
    token, secret = await call(
        ctx,
        ctx.store.create_pool_token,
        pool.id,
        body["kind"],
        name=str(body.get("name") or "").strip(),
        labels=labels,
        ttl=days * 86400.0,
        created_by=actor.id,
    )
    await call(ctx, ctx.audit, actor, "pool.token_create", pool.id, kind=token.kind, token=token.id)
    answer: dict[str, Any] = {"token": token.to_public(ctx.clock()), "secret": secret}
    if token.kind == TOKEN_ENROLL:
        answer["command"] = enroll_command(ctx.config.public_url, secret, pool)
        answer["docker_command"] = enroll_docker_command(ctx.config.public_url, secret, pool)
    else:
        answer["scale_url"] = f"{ctx.config.public_url.rstrip('/')}/runner/v1/pools/{pool.id}/scale"
        answer["scaler_command"] = scaler_command(ctx.config.public_url, secret, pool)
        answer["scaler_commands"] = commands.scaler_commands(ctx.config.public_url, secret, pool.id)
    return json_ok(answer, created=True)


async def revoke_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    pool = await _pool(request)
    token_id = request.match_info["token_id"]
    token = (
        await call(ctx, ctx.store.pool_token, token_id)
        if ids.TOKEN_ID_RE.fullmatch(token_id)
        else None
    )
    if token is None or token.pool_id != pool.id:
        raise not_found("token")
    runners = query_text(request, "runners") in ("1", "true")
    await call(ctx, ctx.store.revoke_pool_token, token.id, runners=runners)
    await call(
        ctx, ctx.audit, actor, "pool.token_revoke", pool.id, token=token.id, runners=bool(runners)
    )
    if runners:
        leases_of(ctx).wake()
    return no_content()


async def _set_draining(request: web.Request, draining: bool) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    runner_id = request.match_info["runner_id"]
    found = (
        await call(ctx, ctx.store.set_runner_draining, runner_id, draining)
        if ids.RUNNER_ID_RE.fullmatch(runner_id)
        else False
    )
    if not found:
        raise not_found("runner")
    await call(ctx, ctx.audit, actor, "runner.drain" if draining else "runner.undrain", runner_id)
    leases_of(ctx).wake()
    return no_content()


async def drain_runner(request: web.Request) -> web.Response:
    return await _set_draining(request, True)


async def undrain_runner(request: web.Request) -> web.Response:
    return await _set_draining(request, False)


# -- members ------------------------------------------------------------------------------


def _desktops_for(ctx: ServerContext, member: Member) -> Optional[Pool]:
    """The desktops' pool, once one of ``member``'s own desktops serves it and it admits them."""
    store = ctx.store
    pool_id = store.desktop_pool_id()
    pool = store.pool(pool_id) if pool_id else None
    if pool is None or not admits(store, pool, pool_settings(pool), member):
        return None
    mine = any(r.owner_id == member.id and r.status == "active" for r in store.runners())
    return pool if mine else None


def _target_view(ctx: ServerContext, target: compute_groups.Target) -> dict[str, Any]:
    """One compute group choice, as a member's pool list shows it (runs under the store)."""
    store = ctx.store
    runners = compute_groups.target_runners(store, target)
    figures = _load_view(ctx, target.pool_ids, runners)
    figures.pop("_online"), figures.pop("_load")
    first = next((p for p in (store.pool(i) for i in target.pool_ids) if p is not None), None)
    rules = _rules_view(pool_settings(first) if first else model.PoolSettings())
    rules["idle_minutes"] = model.tightest_idle(
        rules["idle_minutes"], target.group.max_idle_minutes
    )
    if target.variant is not None:
        rules["requires"] = target.variant.requires().to_public()
    return {
        "id": target.id,
        "name": target.name,
        "static": False,
        "desktop": False,
        # A compute group, or one kind of runner in it (``compute_groups``).
        "group": {"id": target.group.id, "name": target.group.name},
        "variant": (
            {"os": target.variant.os or None, "arch": target.variant.arch or None}
            if target.variant
            else None
        ),
        **figures,
        **rules,
    }


def _member_pools(ctx: ServerContext, member: Member) -> list[dict[str, Any]]:
    """What ``member`` may pick: each compute group (split by kind), then their desktops."""
    out = [_target_view(ctx, t) for t in compute_groups.member_targets(ctx.store, member)]
    desktops = _desktops_for(ctx, member)
    if desktops is not None:
        out.append(_pool_view(ctx, desktops, admin=False, member=member))
    return out


async def list_compute(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    return json_ok({"choices": await call(ctx, _member_pools, ctx, member)})


async def preview(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, PREVIEW_BODY)
    try:
        need = model.parse_requires(body.get("requires"))
    except model.PoolError as exc:
        raise ApiError(400, "invalid_requires", str(exc)) from None
    service = leases_of(ctx)
    asked = tuple(body["pools"])
    try:
        pools, need, _, _ = await call(ctx, service.expand, member, asked, need)
    except LeaseError as exc:
        raise _from_lease_error(exc) from None
    views = await call(ctx, service.views, member, pools)
    if not views:
        raise not_found("pool")
    balance = any(compute_groups.is_target(p) for p in asked)
    result = plan_balanced(views, need) if balance else plan(views, need)
    return json_ok(
        {"plan": result.to_public(), "unsatisfiable": result.unsatisfiable, "class": need.key}
    )


async def list_leases(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    scope = query_text(request, "scope") or "mine"
    if scope == "all" and not member.is_admin:
        raise ApiError(403, "forbidden", "Only an administrator lists everyone's leases.")
    if scope not in ("mine", "all"):
        raise ApiError(400, "invalid_request", "scope is mine or all.")
    state = query_text(request, "state")
    if state and state not in LEASE_STATES:
        raise ApiError(400, "invalid_request", "state is not a lease state.")
    states = (state,) if state else LEASE_LIVE
    page = read_page(request)
    owner: Optional[str] = None if scope == "all" else member.id
    leases = await call(ctx, ctx.store.runner_leases, owner_id=owner, states=states, limit=-1)
    shown, cursor = paged(leases, lambda lease: (lease.requested_at, lease.id), page)
    views = [await call(ctx, _lease_view, ctx, lease) for lease in shown]
    return json_ok({"leases": views, "next_cursor": cursor})


async def request_lease(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, LEASE_BODY)
    service = leases_of(ctx)
    try:
        if body.get("fork_from"):
            return await _fork_lease(request, body)
        made = await service.request(
            member,
            kind=body["kind"],
            pools=body["pools"],
            requires=body.get("requires"),
            hold_minutes=body.get("hold_minutes"),
            idle_minutes=body.get("idle_minutes"),
            label=str(body.get("label") or ""),
            parent_id=str(body.get("parent_id") or ""),
        )
    except LeaseError as exc:
        raise _from_lease_error(exc) from None
    return await _requested(ctx, made)


async def _requested(ctx: ServerContext, made: Requested) -> web.Response:
    return json_ok(
        {
            "lease": await call(ctx, _lease_view, ctx, made.lease),
            "exec_secret": made.exec_secret,
            "plan": made.plan.to_public(),
        },
        created=True,
    )


async def _fork_lease(request: web.Request, body: dict[str, Any]) -> web.Response:
    """A lease on a copy of ``fork_from``'s sandbox, for whoever holds that lease's secret."""
    ctx = ctx_of(request)
    if body["kind"] != "workspace":
        raise ApiError(400, "invalid_request", "Only a workspace lease starts as a copy.")
    source = await lease_opened(request, body["fork_from"])
    made = await leases_of(ctx).fork(
        member_of(request),
        source.id,
        hold_minutes=body.get("hold_minutes"),
        idle_minutes=body.get("idle_minutes"),
        label=str(body.get("label") or ""),
    )
    cloud = api_cloud.service_of(ctx)
    if cloud is not None:
        cloud.wake()
    return await _requested(ctx, made)


async def _lease(request: web.Request, *, folder_readers: bool = False) -> RunnerLease:
    """The lease the path names, when ``member`` may act on it: their own, or any for
    an admin. With ``folder_readers``, also a shared folder's lease for whoever may
    open that folder: they chat on it (``folders.admit_for``), so they read its state
    to wait for it to be placed, and nothing else."""
    ctx = ctx_of(request)
    member = member_of(request)
    lease_id = request.match_info["lease_id"]
    lease = (
        await call(ctx, ctx.store.runner_lease, lease_id)
        if ids.LEASE_ID_RE.fullmatch(lease_id)
        else None
    )
    if lease is None:
        raise not_found("lease")
    if lease.owner_id == member.id or member.is_admin:
        return lease
    if folder_readers and await call(ctx, _opens_folder_of, ctx.store, lease, member):
        return lease
    raise not_found("lease")


def _opens_folder_of(store: Any, lease: RunnerLease, member: Member) -> bool:
    """Whether ``lease`` is a shared folder's that ``member`` may open (runs under the store)."""
    from kiro_crew.kirocrew_server.folders import may_open

    folder = store.folder_for_lease(lease.id)
    return folder is not None and may_open(store, folder, member)


async def get_lease(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    lease = await _lease(request, folder_readers=True)
    return json_ok({"lease": await call(ctx, _lease_view, ctx, lease)})


async def _change(request: web.Request, op: str) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    lease = await _lease(request)
    service = leases_of(ctx)
    try:
        if op == "release":
            body = await read_body(request, RELEASE_BODY)
            lease = await service.release(lease, member, hold=body.get("hold", True))
        elif op == "resume":
            lease = await service.resume(lease, member)
        elif op == "update":
            body = await read_body(request, LEASE_PATCH_BODY)
            if not body:
                raise ApiError(
                    400, "invalid_request", "Change at least one of hold_minutes or label."
                )
            lease = await service.update(
                lease, member, hold_minutes=body.get("hold_minutes"), label=body.get("label")
            )
        else:
            lease = await service.end(lease, END_CANCELLED, member)
    except LeaseError as exc:
        raise _from_lease_error(exc) from None
    return json_ok({"lease": await call(ctx, _lease_view, ctx, lease)})


async def exec_in_lease(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    lease = await owned_lease(request)
    body = await read_body(request, EXEC_BODY)
    service = leases_of(ctx)
    try:
        made = await service.exec(
            lease,
            member,
            body["command"],
            float(body.get("timeout_seconds", DEFAULT_EXEC_SECONDS)),
            upload_id=str(body.get("upload_id") or ""),
            collect=body.get("collect") or (),
        )
    except LeaseError as exc:
        raise _from_lease_error(exc) from None
    found = await service.wait_exec(made.id, float(body.get("wait_seconds", MAX_EXEC_WAIT)))
    done = found or made
    if done.finished:
        return json_ok({"exec": done.to_public()})
    return web.json_response(
        {"exec": done.to_public()}, status=202, headers={"Cache-Control": "no-store"}
    )


async def get_exec(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    lease = await owned_lease(request)
    exec_id = request.match_info["exec_id"]
    wait = query_int(request, "wait", 0, 0, MAX_EXEC_WAIT)
    found = (
        await leases_of(ctx).wait_exec(exec_id, float(wait))
        if ids.EXEC_ID_RE.fullmatch(exec_id)
        else None
    )
    if found is None or found.lease_id != lease.id:
        raise not_found("command")
    return json_ok({"exec": found.to_public()})


async def release_lease(request: web.Request) -> web.Response:
    return await _change(request, "release")


async def resume_lease(request: web.Request) -> web.Response:
    return await _change(request, "resume")


async def update_lease(request: web.Request) -> web.Response:
    return await _change(request, "update")


async def end_lease(request: web.Request) -> web.Response:
    await _change(request, "end")
    return no_content()


_POOL = wrap("pool", ref("Pool"))
_LEASE = wrap("lease", ref("Lease"))
_EXEC = wrap("exec", ref("LeaseExec"))

ROUTES: list[Route] = [
    Route(
        "GET",
        "/admin/pools",
        list_pools_admin,
        "listPoolsAdmin",
        "Every runner pool, with its runners, members, settings and demand",
        access=ACCESS_ADMIN,
        tag="pools",
        query=PAGE_QUERY,
        response=paged_list_of("pools", "Pool"),
    ),
    Route(
        "POST",
        "/admin/pools",
        create_pool,
        "createPool",
        "Create a runner pool",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        body=POOL_BODY,
        response=_POOL,
        status=201,
    ),
    Route(
        "GET",
        _POOL_PATH,
        get_pool_admin,
        "getPoolAdmin",
        "One runner pool, as an administrator sees it",
        access=ACCESS_ADMIN,
        tag="pools",
        response=_POOL,
    ),
    Route(
        "PATCH",
        _POOL_PATH,
        update_pool,
        "updatePool",
        "Rename a pool, change its settings, or replace who may use it",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        body=POOL_PATCH_BODY,
        response=_POOL,
    ),
    Route(
        "DELETE",
        _POOL_PATH,
        delete_pool,
        "deletePool",
        "Remove a pool with no runners and no live leases",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        status=204,
    ),
    Route(
        "GET",
        _POOL_PATH + "/tokens",
        list_tokens,
        "listPoolTokens",
        "A pool's enrollment and scale tokens (never their secrets)",
        access=ACCESS_ADMIN,
        tag="pools",
        response=list_of("tokens", "PoolToken"),
    ),
    Route(
        "POST",
        _POOL_PATH + "/tokens",
        create_token,
        "createPoolToken",
        "Mint an enrollment token (with the command that uses it) or a scale token",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        body=TOKEN_BODY,
        response={
            "type": "object",
            "properties": {
                "token": ref("PoolToken"),
                "secret": {"type": "string"},
                "command": {"type": "string"},
                "scale_url": {"type": "string"},
                "scaler_command": {"type": "string"},
            },
            "required": ["token", "secret"],
        },
        status=201,
    ),
    Route(
        "DELETE",
        _POOL_PATH + "/tokens/{token_id}",
        revoke_token,
        "revokePoolToken",
        "Revoke a pool token; with runners=true, also cut off every runner it enrolled",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        query=(("runners", "string", "true to revoke the runners it enrolled too"),),
        status=204,
    ),
    Route(
        "POST",
        "/admin/runners/{runner_id}/drain",
        drain_runner,
        "drainRunner",
        "Stop placing leases on a runner; the ones it holds finish",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        status=204,
    ),
    Route(
        "POST",
        "/admin/runners/{runner_id}/undrain",
        undrain_runner,
        "undrainRunner",
        "Take a draining runner back: leases are placed on it again",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        status=204,
    ),
    Route(
        "GET",
        "/compute",
        list_compute,
        "listCompute",
        "The compute choices the caller may use (each compute group, one per kind of runner"
        " when split, then their own desktops): what their runners are, what is free and"
        " the typical wait",
        description="Bounded by the groups an administrator made, so it is never paged.",
        tag="pools",
        response=list_of("choices", "ComputeChoice"),
    ),
    Route(
        "POST",
        "/compute/preview",
        preview,
        "previewPlacement",
        "Where a lease with these requirements would go now, pool by pool",
        tag="pools",
        body=PREVIEW_BODY,
        response={
            "type": "object",
            "properties": {
                "plan": {"type": "object"},
                "unsatisfiable": {"type": "boolean"},
                "class": {"type": "string"},
            },
        },
    ),
    Route(
        "GET",
        "/leases",
        list_leases,
        "listLeases",
        "The caller's live leases, oldest first (scope=all, for an administrator, everyone's)",
        tag="pools",
        query=(
            ("scope", "string", "mine (default) or all"),
            ("state", "string", "Only leases in this state; live ones when left out"),
            *PAGE_QUERY,
        ),
        response=paged_list_of("leases", "Lease"),
    ),
    Route(
        "POST",
        "/leases",
        request_lease,
        "requestLease",
        "Ask for a runner: a workspace for a chat, or one an agent borrows for a step",
        description=(
            "exec_secret is shown once: the caller keeps it and sends it as"
            f" {LEASE_SECRET_HEADER} to work in the lease (commands, files, sessions). 409 unsatisfiable names what no runner in the pools has."
            " With fork_from, 409 fork_unsupported when that lease's sandbox cannot be"
            " copied and fork_limit when it, the pool or you may have no more."
        ),
        tag="pools",
        body=LEASE_BODY,
        response={
            "type": "object",
            "properties": {
                "lease": ref("Lease"),
                "exec_secret": {"type": "string"},
                "plan": {"type": "object"},
            },
            "required": ["lease", "exec_secret"],
        },
        status=201,
    ),
    Route("GET", _LEASE_PATH, get_lease, "getLease", "One lease", tag="pools", response=_LEASE),
    Route(
        "PATCH",
        _LEASE_PATH,
        update_lease,
        "updateLease",
        "Change a live lease: how long it keeps its runner once released, or its label",
        tag="pools",
        body=LEASE_PATCH_BODY,
        response=_LEASE,
    ),
    Route(
        "POST",
        _LEASE_PATH + "/release",
        release_lease,
        "releaseLease",
        "Stop using the runner; it is held for the lease's hold unless hold is false",
        tag="pools",
        body=RELEASE_BODY,
        response=_LEASE,
    ),
    Route(
        "POST",
        _LEASE_PATH + "/resume",
        resume_lease,
        "resumeLease",
        "Take a held lease back on the runner that kept it",
        tag="pools",
        response=_LEASE,
    ),
    Route(
        "POST",
        _LEASE_PATH + "/exec",
        exec_in_lease,
        "execInLease",
        "Run a command in the lease's folder on its runner",
        tag="pools",
        parameters=(SECRET_PARAMETER,),
        body=EXEC_BODY,
        response=_EXEC,
        description="Answers 200 once it finishes within wait_seconds, else 202; then poll.",
    ),
    Route(
        "GET",
        _LEASE_PATH + "/exec/{exec_id}",
        get_exec,
        "getLeaseExec",
        "A command's state, exit code and output",
        tag="pools",
        parameters=(SECRET_PARAMETER,),
        response=_EXEC,
        query=(("wait", "integer", "Seconds to wait for it to finish (0-55)."),),
    ),
    Route(
        "DELETE",
        _LEASE_PATH,
        end_lease,
        "endLease",
        "End the lease now; its runner forgets the workspace",
        tag="pools",
        status=204,
    ),
    *api_transfers.ROUTES,
    Route(
        "GET",
        _LEASE_PATH + "/session",
        session_channel.client_session,
        "attachLeaseSession",
        "Attach to the agent sessions the lease's runner hosts",
        description=(
            "A WebSocket carrying the session channel's JSON frames: hello, then acp frames"
            " naming a session; the host's acp, state and error frames come back."
        ),
        tag="pools",
        parameters=(SECRET_PARAMETER,),
        extra={"responses": {"101": {"description": "Switched to a WebSocket."}}},
    ),
    *api_metrics.ROUTES,
    *api_compute_groups.ROUTES,
    *api_cloud.ROUTES,
]
