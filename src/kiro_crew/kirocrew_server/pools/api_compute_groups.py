"""The ``/api/v1/admin/compute-groups`` routes: how an admin shares runner pools.

An admin names a group, picks its pools (or every pool), says whether it is
offered split by operating system and architecture, and who may use it
(:mod:`.compute_groups`). Each view carries the choices a member is offered
now. Rows join :data:`~kiro_crew.kirocrew_server.pools.api.ROUTES`.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ACCESS_ADMIN,
    PAGE_QUERY,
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
from kiro_crew.kirocrew_server.pools import compute_groups
from kiro_crew.kirocrew_server.pools.model import MAX_IDLE_MINUTES
from kiro_crew.kirocrew_server.pools.store_compute_groups import MAX_GROUP_POOLS, ComputeGroup
from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER

_PATH = "/admin/compute-groups"
_GROUP_PATH = _PATH + "/{group_id}"
_NAME = {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"^[^\x00-\x1f\x7f]+$"}
GROUP_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {
        "name": _NAME,
        "all_pools": {"type": "boolean", "description": "Every pool, made now or later."},
        "pools": {
            "type": "array",
            "maxItems": MAX_GROUP_POOLS,
            "items": {"type": "string", "maxLength": 40},
            "description": "The pools it shares, in the order a lease tries them.",
        },
        "split": {
            "type": "boolean",
            "description": "Offer one choice per OS and architecture when it has several.",
        },
        "everyone": {"type": "boolean"},
        "max_idle_minutes": {
            "type": "integer",
            "minimum": 0,
            "maximum": MAX_IDLE_MINUTES,
            "description": "Release a lease this many minutes after work on it stops, at"
            " most; 0 leaves it to each pool.",
        },
        "members": {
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
            "description": "Members by id and groups by key (provider:group), when not everyone.",
        },
    },
}
GROUP_PATCH_BODY: dict[str, Any] = {**GROUP_BODY, "required": []}
_GROUP = wrap("group", ref("ComputeGroup"))


def _grantee_label(ctx: ServerContext, kind: str, grantee: str) -> str:
    if kind == GRANTEE_MEMBER:
        member = ctx.store.member(grantee)
        return member.label if member else grantee
    return grantee.split(":", 1)[-1]


def group_view(ctx: ServerContext, group: ComputeGroup) -> dict[str, Any]:
    """A group as an admin edits it, with what members are offered now (runs under the store)."""
    store = ctx.store
    names = {p.id: p.name for p in store.pools()}
    choices = [
        {
            "id": target.id,
            "name": target.name,
            "runners": len(compute_groups.target_runners(store, target)),
        }
        for target in compute_groups.targets_of(store, group)
    ]
    return {
        "id": group.id,
        "name": group.name,
        "all_pools": group.all_pools,
        "pools": [
            {"id": p, "name": names.get(p, p)} for p in compute_groups.group_pool_ids(store, group)
        ],
        "split": group.split,
        "everyone": group.everyone,
        "max_idle_minutes": group.max_idle_minutes,
        "members": [
            {
                "type": m.grantee_type,
                "id": m.grantee,
                "label": _grantee_label(ctx, m.grantee_type, m.grantee),
            }
            for m in store.compute_group_members(group.id)
        ],
        "choices": choices,
        "created_at": group.created_at,
    }


def _members(raw: object) -> list[tuple[str, str]]:
    return [(str(m["type"]), str(m["id"])) for m in raw] if isinstance(raw, list) else []


async def _group(request: web.Request) -> ComputeGroup:
    ctx = ctx_of(request)
    group_id = request.match_info["group_id"]
    group = (
        await call(ctx, ctx.store.compute_group, group_id)
        if ids.COMPUTE_GROUP_ID_RE.fullmatch(group_id)
        else None
    )
    if group is None:
        raise not_found("group")
    return group


async def list_groups(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    groups = await call(ctx, ctx.store.compute_groups)
    shown, next_cursor = paged(groups, lambda g: (g.name.lower(), g.id), page)
    views = [await call(ctx, group_view, ctx, g) for g in shown]
    return json_ok({"groups": views, "next_cursor": next_cursor})


async def create_group(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, GROUP_BODY)
    group = await call(
        ctx,
        ctx.store.create_compute_group,
        body["name"].strip(),
        all_pools=bool(body.get("all_pools", False)),
        pool_ids=tuple(body.get("pools") or ()),
        split=bool(body.get("split", True)),
        everyone=bool(body.get("everyone", True)),
        members=_members(body.get("members")),
        max_idle_minutes=int(body.get("max_idle_minutes", 0)),
        created_by=actor.id,
    )
    await call(ctx, ctx.audit, actor, "compute_group.create", group.id, name=group.name)
    return json_ok({"group": await call(ctx, group_view, ctx, group)}, created=True)


async def update_group(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    group = await _group(request)
    body = await read_body(request, GROUP_PATCH_BODY)
    updated = await call(
        ctx,
        ctx.store.update_compute_group,
        group.id,
        name=body["name"].strip() if "name" in body else None,
        all_pools=body.get("all_pools"),
        pool_ids=tuple(body["pools"]) if "pools" in body else None,
        split=body.get("split"),
        everyone=body.get("everyone"),
        members=_members(body["members"]) if "members" in body else None,
        max_idle_minutes=body.get("max_idle_minutes"),
    )
    await call(ctx, ctx.audit, actor, "compute_group.update", group.id, keys=sorted(body))
    return json_ok({"group": await call(ctx, group_view, ctx, updated or group)})


async def delete_group(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    group = await _group(request)
    await call(ctx, ctx.store.delete_compute_group, group.id)
    await call(ctx, ctx.audit, actor, "compute_group.delete", group.id, name=group.name)
    return no_content()


ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_groups,
        "listComputeGroups",
        "Every compute group: its pools, who may use it and the choices it offers now",
        access=ACCESS_ADMIN,
        tag="pools",
        query=PAGE_QUERY,
        response=paged_list_of("groups", "ComputeGroup"),
    ),
    Route(
        "POST",
        _PATH,
        create_group,
        "createComputeGroup",
        "Share runner pools under one name",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        body=GROUP_BODY,
        response=_GROUP,
        status=201,
    ),
    Route(
        "PATCH",
        _GROUP_PATH,
        update_group,
        "updateComputeGroup",
        "Rename a compute group, change its pools or split, or replace who may use it",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        body=GROUP_PATCH_BODY,
        response=_GROUP,
    ),
    Route(
        "DELETE",
        _GROUP_PATH,
        delete_group,
        "deleteComputeGroup",
        "Stop sharing a compute group (refused while a shared folder lives on it)",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        status=204,
    ),
]
