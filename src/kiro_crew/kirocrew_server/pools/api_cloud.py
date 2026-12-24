"""The ``/api/v1/admin/pools/{pool_id}/cloud`` routes: a pool's cloud sandbox provider.

An admin points a pool at a cloud sandbox provider (:mod:`.cloud_sandboxes`):
its template, its API address for an E2B-compatible service, a size and a
lifetime, and the provider's API key, which is write-only (sealed at rest, shown
back as its last four characters). The answer carries what the last pass of the
sandbox loop (:mod:`.cloud_runners`) found. The files that build a template are
among the deploy templates (:mod:`.deploy_templates`).
Rows join :data:`~kiro_crew.kirocrew_server.pools.api.ROUTES`.
"""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ACCESS_ADMIN,
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    no_content,
    not_found,
    read_body,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools.cloud_runners import EXTRA_KEY, CloudRunners
from kiro_crew.kirocrew_server.pools.store_cloud import PoolCloud
from kiro_crew.kirocrew_server.pools.store_pools import Pool
from kiro_crew.kirocrew_server.secret_box import hint

_PATH = "/admin/pools/{pool_id}/cloud"
CLOUD_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["template"],
    "properties": {
        "provider": {"type": "string", "enum": list(cloud.PROVIDERS)},
        "template": {"type": "string", "maxLength": 128},
        "api_url": {
            "type": "string",
            "maxLength": 256,
            "description": "Where the service speaks E2B's API; left out, hosted E2B.",
        },
        "sandbox_domain": {"type": "string", "maxLength": 259},
        "connect_to": {
            "type": "string",
            "maxLength": 64,
            "description": "A loopback address the provider's names connect to, skipping DNS.",
        },
        "cpu_count": {"type": "integer"},
        "memory_mb": {"type": "integer"},
        "max_lifetime_minutes": {"type": "integer"},
        "suspend_days": {
            "type": "integer",
            "description": "Days an idle chat's sandbox stays suspended; 0 suspends none.",
        },
        "suspend_per_person": {
            "type": "integer",
            "description": "Suspended sandboxes one person keeps; the oldest goes for another.",
        },
        "snapshot_days": {
            "type": "integer",
            "description": (
                "Days an idle chat's encrypted snapshot is kept once its sandbox is gone;"
                " 0 saves none."
            ),
        },
        "enabled": {"type": "boolean"},
        "api_key": {
            "type": "string",
            "maxLength": 512,
            "description": "The provider's API key; required the first time, kept when left out.",
        },
    },
}
_CLOUD = {
    "type": "object",
    "properties": {
        "cloud": {
            "type": ["object", "null"],
            "description": (
                "{provider, template, api_url, sandbox_domain, connect_to, cpu_count, memory_mb,"
                " max_lifetime_minutes, suspend_days, suspend_per_person, snapshot_days, enabled,"
                " key_set, key_hint, updated_at, status}"
            ),
        },
    },
    "required": ["cloud"],
}


def service_of(ctx: ServerContext) -> Optional[CloudRunners]:
    service = ctx.extras.get(EXTRA_KEY)
    return service if isinstance(service, CloudRunners) else None


def view(ctx: ServerContext, row: Optional[PoolCloud]) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    try:
        settings = cloud.parse_settings(row.config).to_public()
    except cloud.CloudError:
        settings = dict(row.config)
    service = service_of(ctx)
    status = service.status.get(row.pool_id) if service else None
    return {
        **settings,
        "enabled": row.enabled,
        "key_set": bool(row.key_sealed),
        "key_hint": row.key_hint or None,
        "updated_at": row.updated_at,
        # Only the server process running the loop has one.
        "status": status.to_public() if status else None,
    }


def answer(ctx: ServerContext, row: Optional[PoolCloud]) -> dict[str, Any]:
    return {"cloud": view(ctx, row)}


async def _pool(request: web.Request) -> Pool:
    ctx = ctx_of(request)
    pool_id = request.match_info["pool_id"]
    pool = await call(ctx, ctx.store.pool, pool_id) if ids.POOL_ID_RE.fullmatch(pool_id) else None
    if pool is None:
        raise not_found("pool")
    return pool


async def get_cloud(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    pool = await _pool(request)
    row = await call(ctx, ctx.store.pool_cloud, pool.id)
    return json_ok(answer(ctx, row))


async def set_cloud(request: web.Request) -> web.Response:
    from kiro_crew.kirocrew_server.harness_sign_ins import box_of

    ctx = ctx_of(request)
    actor = member_of(request)
    pool = await _pool(request)
    if pool.id in (
        await call(ctx, ctx.store.static_pool_id),
        await call(ctx, ctx.store.desktop_pool_id),
    ):
        raise ApiError(
            400, "fixed_pool", "Cloud sandboxes start runners for a pool of your own, not this one."
        )
    body = await read_body(request, CLOUD_BODY)
    try:
        settings = cloud.parse_settings(body)
        key = cloud.check_key(body["api_key"]) if body.get("api_key") else ""
    except cloud.CloudError as exc:
        raise ApiError(400, "invalid_cloud", str(exc), {"field": exc.field}) from None
    current = await call(ctx, ctx.store.pool_cloud, pool.id)
    if not key and (current is None or not current.key_sealed):
        raise ApiError(
            400, "invalid_cloud", "api_key: the provider's API key is needed", {"field": "api_key"}
        )
    sealed = box_of(ctx).seal(key, cloud.key_context(pool.id)) if key else None
    row = await call(
        ctx,
        ctx.store.set_pool_cloud,
        pool.id,
        provider=settings.provider,
        config=settings.to_public(),
        enabled=bool(body.get("enabled", True)),
        updated_by=actor.id,
        key_sealed=sealed,
        key_hint=hint(key) if key else "",
    )
    await call(
        ctx,
        ctx.audit,
        actor,
        "pool.cloud_set",
        pool.id,
        provider=settings.provider,
        template=settings.template,
        enabled=row.enabled,
        key_changed=bool(key),
    )
    service = service_of(ctx)
    if service is not None:
        service.wake()
    return json_ok(answer(ctx, row))


async def delete_cloud(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    pool = await _pool(request)
    if not await call(ctx, ctx.store.delete_pool_cloud, pool.id):
        raise not_found("cloud setting")
    await call(ctx, ctx.audit, actor, "pool.cloud_remove", pool.id)
    service = service_of(ctx)
    if service is not None:
        service.wake()
    return no_content()


ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        get_cloud,
        "getPoolCloud",
        "The cloud sandbox provider that starts the pool's runners, and what it runs now",
        access=ACCESS_ADMIN,
        tag="pools",
        response=_CLOUD,
    ),
    Route(
        "PUT",
        _PATH,
        set_cloud,
        "setPoolCloud",
        "Start the pool's runners as cloud sandboxes, or change how",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        body=CLOUD_BODY,
        response=_CLOUD,
        description=(
            "Each sandbox serves one lease and is stopped when it ends. An idle chat's is"
            " suspended for up to suspend_days first, and its files are kept as a snapshot for"
            " snapshot_days after that."
        ),
    ),
    Route(
        "DELETE",
        _PATH,
        delete_cloud,
        "deletePoolCloud",
        "Stop starting cloud sandboxes for the pool; the ones running are stopped",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        status=204,
    ),
]
