"""``/api/v1/admin/runners``: the runner list, one runner's page and its settings.

A runner's view is what it reported (``info``, ``facts``) beside what an admin
set (``name``, ``capacity``, ``settings``) and what the server derives from both
with :mod:`~kiro_crew.kirocrew_server.pools.runner_settings`: the isolations it
supports and is offered for, its effective capacity and the capacity its CPU and
memory recommend. One runner's page adds the leases it holds.
"""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    call,
    ctx_of,
    json_ok,
    member_of,
    not_found,
    paged,
    query_text,
    read_body,
    read_page,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import api as pools_api
from kiro_crew.kirocrew_server.pools import deploy_templates
from kiro_crew.kirocrew_server.pools import model as pool_model
from kiro_crew.kirocrew_server.pools import runner_settings as rs
from kiro_crew.kirocrew_server.pools.leases import LeaseService, pool_settings
from kiro_crew.kirocrew_server.store import Runner, Store

#: A runner that has not polled for this long is shown offline.
RUNNER_ONLINE_SECONDS = 120
#: Leases one runner's page lists.
DETAIL_LIST_MAX = 200
_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$"

UPDATE_RUNNER_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "At least one of name, capacity, isolations or labels.",
    "properties": {
        "name": {"type": "string", "pattern": _NAME_PATTERN},
        "labels": {
            "type": "array",
            "maxItems": pool_model.MAX_LABELS,
            "items": {"type": "string", "maxLength": 63},
            "description": "The runner's own labels, replacing the ones it has. Its"
            " pool's labels and the tags its facts give it (os=, arch=, gpu) apply"
            " beside them and are not set here.",
        },
        "capacity": {"type": "integer", "minimum": 1, "maximum": rs.MAX_CAPACITY},
        "isolations": {
            "type": ["array", "null"],
            "minItems": 1,
            "maxItems": len(rs.ISOLATIONS),
            "items": {"type": "string", "enum": list(rs.ISOLATIONS)},
            "description": "The isolations this runner is offered for; null goes back to"
            " the one its agent was started for.",
        },
    },
}


def runner_view(
    runner: Runner,
    *,
    now: float,
    load: int,
    pool_name: Optional[str],
    pool_labels: tuple[str, ...] = (),
) -> dict[str, Any]:
    """The public view of one runner, with what the server derives from it.

    ``labels`` are the ones an admin set on the runner; ``pool_labels`` its pool
    gives it, and ``tags`` its facts give it (``os=``, ``arch=``, ``gpu``). A lease
    asking for a label matches any of the three.
    """
    out = runner.to_public()
    out["pool_labels"] = list(pool_labels)
    out["tags"] = list(pool_model.system_tags(runner.facts))
    offered = rs.offered_isolations(runner.info, runner.settings)
    supported = rs.supported_isolations(runner.info)
    out["load"] = load
    out["pool_name"] = pool_name
    out["online"] = bool(
        runner.status == "active" and now - runner.last_seen_at <= RUNNER_ONLINE_SECONDS
    )
    out["capacity"] = rs.effective_capacity(runner.capacity, offered)
    out["isolations"] = {
        "supported": list(supported) if supported is not None else None,
        "offered": list(offered),
        "chosen": rs.chosen_isolations(runner.settings) is not None,
        "nested": rs.nested_strategy(runner.info) or None,
    }
    out["recommended_capacity"] = rs.recommended_capacity(runner.facts, offered)
    return out


def _views_sync(ctx: ServerContext, store: Store) -> list[dict[str, Any]]:
    # A runner's slots hold leases: they are its load.
    leases = store.runner_lease_load()
    pools = {p.id: p for p in store.pools()}
    labels = {p.id: pool_settings(p).labels for p in pools.values()}
    now = ctx.clock()
    return [
        runner_view(
            r,
            now=now,
            load=leases.get(r.id, 0),
            pool_name=pools[r.pool_id].name if r.pool_id in pools else None,
            pool_labels=labels.get(r.pool_id or "", ()),
        )
        for r in store.runners()
    ]


def _detail_sync(ctx: ServerContext, store: Store, runner_id: str) -> Optional[dict[str, Any]]:
    runner = store.runner(runner_id)
    if runner is None:
        return None
    leases = store.runner_leases(runner_id=runner.id, limit=DETAIL_LIST_MAX)
    pool = store.pool(runner.pool_id) if runner.pool_id else None
    view = runner_view(
        runner,
        now=ctx.clock(),
        load=store.runner_lease_load().get(runner.id, 0),
        pool_name=pool.name if pool else None,
        pool_labels=pool_settings(pool).labels if pool else (),
    )
    owners: dict[str, Optional[str]] = {}
    out: list[dict[str, Any]] = []
    for lease in leases:
        if lease.owner_id not in owners:
            member = store.member(lease.owner_id)
            owners[lease.owner_id] = member.label if member else None
        out.append({**lease.to_public(), "owner_label": owners[lease.owner_id]})
    view["leases"] = out
    return view


async def list_runners(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    views = await call(ctx, _views_sync, ctx, ctx.store)
    shown, cursor = paged(views, lambda r: (str(r["name"]).lower(), str(r["id"])), page)
    return json_ok({"runners": shown, "next_cursor": cursor})


def _runner_id(request: web.Request) -> str:
    runner_id = request.match_info.get("runner_id", "")
    if not ids.RUNNER_ID_RE.fullmatch(runner_id):
        raise not_found("runner")
    return runner_id


async def get_runner(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    view = await call(ctx, _detail_sync, ctx, ctx.store, _runner_id(request))
    if view is None:
        raise not_found("runner")
    return json_ok({"runner": view})


def _update_sync(
    ctx: ServerContext, store: Store, runner_id: str, body: dict[str, Any]
) -> Optional[tuple[Runner, dict[str, Any]]]:
    """Check and apply ``body``; the runner after it and what changed, None when gone."""
    runner = store.runner(runner_id)
    if runner is None:
        return None
    changed: dict[str, Any] = {}
    settings: Optional[dict[str, Any]] = None
    if "isolations" in body:
        if body["isolations"] is None:
            settings = {rs.SETTING_ISOLATIONS: None}
        else:
            try:
                chosen = rs.check_isolations(body["isolations"], runner.info)
            except rs.RunnerSettingsError as exc:
                raise ApiError(400, "invalid_isolations", str(exc)) from None
            settings = {rs.SETTING_ISOLATIONS: list(chosen)}
        changed["isolations"] = body["isolations"]
    capacity = body.get("capacity")
    if capacity is not None:
        if runner.ephemeral and capacity != 1:
            raise ApiError(
                400, "invalid_capacity", "an ephemeral runner holds one lease and then exits"
            )
        changed["capacity"] = capacity
    name = body.get("name")
    if name is not None:
        changed["name"] = name
    labels: Optional[tuple[str, ...]] = None
    if "labels" in body:
        try:
            labels = pool_model.parse_labels(body["labels"], "labels", own=True)
        except pool_model.PoolError as exc:
            raise ApiError(400, "invalid_labels", str(exc)) from None
        changed["labels"] = list(labels)
    updated = store.update_runner(
        runner_id, name=name, capacity=capacity, settings=settings, labels=labels
    )
    if updated is None:
        return None
    return updated, changed


async def update_runner(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    runner_id = _runner_id(request)
    body = await read_body(request, UPDATE_RUNNER_BODY)
    if not body:
        raise ApiError(
            400, "invalid_request", "Change at least one of name, capacity, isolations or labels."
        )
    answer = await call(ctx, _update_sync, ctx, ctx.store, runner_id, body)
    if answer is None:
        raise not_found("runner")
    runner, changed = answer
    await call(ctx, ctx.audit, actor, "runner.update", runner.id, **changed)
    # A runner with more room or another isolation may place a waiting lease now.
    service = ctx.extras.get(pools_api.LEASES_KEY)
    if isinstance(service, LeaseService):
        service.wake()
    view = await call(ctx, _detail_sync, ctx, ctx.store, runner.id)
    return json_ok({"runner": view})


async def list_deploy_templates(request: web.Request) -> web.Response:
    """The files and commands that add runners, filled in for this server (and ``pool``)."""
    ctx = ctx_of(request)
    pool_id = query_text(request, "pool")
    if pool_id and not ids.POOL_ID_RE.fullmatch(pool_id):
        raise ApiError(400, "invalid_request", "pool must be a pool id (p-...)")
    targets = deploy_templates.catalog(ctx.config.public_url, pool_id=pool_id or None)
    return json_ok({"targets": targets, "placeholders": deploy_templates.TOKEN_PLACEHOLDERS})
