"""The ``/api/v1/admin/groups`` routes: groups an admin keeps by hand, beside the provider's.

An admin names a group and picks its members here (:mod:`.store_member_groups`).
Wherever a share, pool or compute group takes a group, it takes one of these by
its key, ``local:<name>``, the same as an identity provider's group, and the
directory lists them. Rows join :data:`~kiro_crew.kirocrew_server.api.ROUTES`.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_account import person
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
from kiro_crew.kirocrew_server.store_member_groups import (
    MAX_GROUP_MEMBERS,
    MAX_GROUP_NAME,
    MemberGroup,
)

_PATH = "/admin/groups"
_GROUP_PATH = _PATH + "/{group_id}"
GROUP_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {
        "name": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_GROUP_NAME,
            "pattern": r"^[^\x00-\x1f\x7f]+$",
        },
        "members": {
            "type": "array",
            "maxItems": MAX_GROUP_MEMBERS,
            "items": {"type": "string", "maxLength": 40},
            "description": "The member ids in it; replaces who it holds.",
        },
    },
}
GROUP_PATCH_BODY: dict[str, Any] = {**GROUP_BODY, "required": []}
_GROUP = wrap("group", ref("MemberGroup"))


def group_view(ctx: ServerContext, group: MemberGroup) -> dict[str, Any]:
    """A group as an admin edits it (runs under the store)."""
    return {
        "id": group.id,
        "name": group.name,
        "key": group.key,
        "members": [person(ctx.store.member(m), m) for m in group.member_ids],
        "created_at": group.created_at,
        "updated_at": group.updated_at,
    }


async def _group(request: web.Request) -> MemberGroup:
    ctx = ctx_of(request)
    group_id = request.match_info["group_id"]
    group = (
        await call(ctx, ctx.store.member_group, group_id)
        if ids.MEMBER_GROUP_ID_RE.fullmatch(group_id)
        else None
    )
    if group is None:
        raise not_found("group")
    return group


async def list_groups(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    page = read_page(request)
    groups = await call(ctx, ctx.store.member_groups)
    shown, next_cursor = paged(groups, lambda g: (g.name.lower(), g.id), page)
    views = [await call(ctx, group_view, ctx, g) for g in shown]
    return json_ok({"groups": views, "next_cursor": next_cursor})


async def create_group(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    body = await read_body(request, GROUP_BODY)
    group = await call(
        ctx,
        ctx.store.create_member_group,
        body["name"],
        member_ids=tuple(body.get("members") or ()),
        created_by=actor.id,
    )
    await call(
        ctx,
        ctx.audit,
        actor,
        "member_group.create",
        group.id,
        name=group.name,
        members=len(group.member_ids),
    )
    return json_ok({"group": await call(ctx, group_view, ctx, group)}, created=True)


async def update_group(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    group = await _group(request)
    body = await read_body(request, GROUP_PATCH_BODY)
    updated = await call(
        ctx,
        ctx.store.update_member_group,
        group.id,
        name=body.get("name"),
        member_ids=tuple(body["members"]) if "members" in body else None,
    )
    if updated is None:
        raise not_found("group")
    detail: dict[str, Any] = {"keys": sorted(body)}
    if updated.name != group.name:
        detail["name"] = updated.name
        detail["was"] = group.name
    if "members" in body:
        before, after = set(group.member_ids), set(updated.member_ids)
        detail["added"] = sorted(after - before)
        detail["removed"] = sorted(before - after)
    await call(ctx, ctx.audit, actor, "member_group.update", group.id, **detail)
    return json_ok({"group": await call(ctx, group_view, ctx, updated)})


async def delete_group(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    actor = member_of(request)
    group = await _group(request)
    await call(ctx, ctx.store.delete_member_group, group.id)
    await call(ctx, ctx.audit, actor, "member_group.delete", group.id, name=group.name)
    return no_content()


ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_groups,
        "listMemberGroups",
        "Every group kept on this server, with its members",
        access=ACCESS_ADMIN,
        tag="admin",
        query=PAGE_QUERY,
        response=paged_list_of("groups", "MemberGroup"),
    ),
    Route(
        "POST",
        _PATH,
        create_group,
        "createMemberGroup",
        "Make a group on this server and pick its members",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="admin",
        body=GROUP_BODY,
        response=_GROUP,
        status=201,
    ),
    Route(
        "PATCH",
        _GROUP_PATH,
        update_group,
        "updateMemberGroup",
        "Rename a group (what it was given follows) or replace its members",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="admin",
        body=GROUP_PATCH_BODY,
        response=_GROUP,
    ),
    Route(
        "DELETE",
        _GROUP_PATH,
        delete_group,
        "deleteMemberGroup",
        "Remove a group and everything shared with it",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="admin",
        status=204,
    ),
]
