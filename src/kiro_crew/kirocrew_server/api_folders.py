"""The ``/api/v1/folders`` routes: shared folders and sessions, their shares and their chats.

A member makes a folder on a pool they may use, shares it with people and groups,
opens it (which makes sure its lease is on a runner) and lists or starts its
sessions. A client then attaches to the folder's lease over the session channel
(``GET /api/v1/leases/{lease_id}/session``) and names one of the folder's
sessions in every frame. Rules: :mod:`.folders`. Rows join :data:`ROUTES`, which
:mod:`.api` registers with the rest.

Made with ``kind: "session"`` it is one chat shared on its own: the answer carries
that chat (``session``), and a second one is refused (``409 one_session``).
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from kiro_crew.kirocrew_server import folders, ids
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
from kiro_crew.kirocrew_server.pools import compute_groups, held_sign_ins
from kiro_crew.kirocrew_server.pools.api import leases_of
from kiro_crew.kirocrew_server.pools.leases import END_CANCELLED, LeaseError, admits, pool_settings
from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER, Member
from kiro_crew.kirocrew_server.store_folders import (
    FOLDER_KINDS,
    GRANTEE_EMAIL,
    KIND_FOLDER,
    KIND_SESSION,
    Folder,
)

_NAME = {
    "type": "string",
    "minLength": 1,
    "maxLength": folders.MAX_NAME,
    "pattern": r"^[^\x00-\x1f\x7f]+$",
}
_TITLE = {
    "type": "string",
    "maxLength": folders.MAX_TITLE,
    "pattern": r"^[^\x00-\x1f\x7f]*$",
}
_SHARES = {
    "type": "array",
    "maxItems": folders.MAX_SHARES,
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["type", "id"],
        "properties": {
            "type": {"type": "string", "enum": [GRANTEE_MEMBER, GRANTEE_GROUP, GRANTEE_EMAIL]},
            "id": {"type": "string", "minLength": 1, "maxLength": 200},
        },
    },
    "description": "Members by id, groups by key (provider:group), or people by verified email.",
}
CREATE_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "pool_id"],
    "properties": {
        "name": _NAME,
        "pool_id": {"type": "string"},
        "shares": _SHARES,
        "kind": {
            "type": "string",
            "enum": list(FOLDER_KINDS),
            "default": KIND_FOLDER,
            "description": "session: share one chat, made here with the folder's name.",
        },
    },
}
RENAME_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {"name": _NAME},
}
SHARES_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["shares"],
    "properties": {"shares": _SHARES},
}
SESSION_BODY: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"title": _TITLE},
}


def _from(exc: folders.FolderError | LeaseError) -> ApiError:
    return ApiError(exc.status, exc.code, str(exc))


async def _folder(request: web.Request) -> Folder:
    ctx = ctx_of(request)
    found = await call(
        ctx, folders.visible, ctx.store, request.match_info["folder_id"], member_of(request)
    )
    if found is None:
        raise not_found("folder")
    return found


def _manager(folder: Folder, member: Member) -> None:
    if not folders.may_manage(folder, member):
        raise ApiError(403, "forbidden", "Only the folder's owner or an admin may change it.")


async def _opener(request: web.Request, folder: Folder, member: Member) -> None:
    ctx = ctx_of(request)
    if not await call(ctx, folders.may_open, ctx.store, folder, member):
        raise ApiError(403, "forbidden", "This folder is not shared with you.")


async def _shown(request: web.Request, folder: Folder) -> dict[str, Any]:
    ctx = ctx_of(request)
    return await call(ctx, folders.view, ctx, folder, member_of(request))  # type: ignore[no-any-return]


# -- folders -------------------------------------------------------------------------------


async def list_folders(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    page = read_page(request)
    found = await call(ctx, ctx.store.folders_for, member)
    shown, next_cursor = paged(found, lambda f: (f.name.lower(), f.id), page)
    views = [await call(ctx, folders.view, ctx, f, member) for f in shown]
    return json_ok({"folders": views, "next_cursor": next_cursor})


def _check_pool(ctx: Any, pool_id: str, member: Member) -> None:
    """Refuse a place for a folder ``member`` may not use: a pool, or a compute group's choice."""
    store = ctx.store
    if compute_groups.is_target(pool_id):
        try:
            compute_groups.resolve(store, member, pool_id)
        except compute_groups.TargetError as exc:
            raise folders.FolderError(exc.status, exc.code, str(exc)) from None
        return
    pool = store.pool(pool_id) if ids.POOL_ID_RE.fullmatch(pool_id) else None
    if pool is None or not admits(store, pool, pool_settings(pool), member):
        raise folders.FolderError(404, "pool_not_found", "No pool by that id that you may use.")
    if pool.id == store.desktop_pool_id():
        # Everyone it is shared with would run their turns on its owner's computer.
        raise folders.FolderError(
            400, "desktop_pool", "A shared folder lives on a runner pool, not on a desktop."
        )


async def create_folder(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, CREATE_BODY)
    name = body["name"].strip()
    if not name:
        raise ApiError(400, "invalid_name", "Name the folder.")
    try:
        await call(ctx, _check_pool, ctx, body["pool_id"], member)
    except (folders.FolderError, LeaseError) as exc:
        raise _from(exc) from None
    folder = await call(
        ctx,
        ctx.store.create_folder,
        ids.new_folder_id(),
        name,
        member.id,
        body["pool_id"],
        session_id=ids.new_folder_session_id() if body.get("kind") == KIND_SESSION else "",
    )
    try:
        if body.get("shares"):
            shares = await call(ctx, folders.resolve_shares, ctx.store, folder, body["shares"])
            await call(ctx, ctx.store.set_folder_shares, folder.id, shares)
        folder, _lease = await folders.ensure_lease(ctx, leases_of(ctx), folder, member)
    except (folders.FolderError, LeaseError) as exc:
        # A refused create leaves nothing behind: the caller got no folder id to
        # remove it by, and a retry would otherwise list it twice.
        await call(ctx, ctx.store.delete_folder, folder.id)
        raise _from(exc) from None
    await call(ctx, folders.audit, ctx, member, "folder.create", folder, name=name)
    return json_ok({"folder": await _shown(request, folder)}, created=True)


async def get_folder(request: web.Request) -> web.Response:
    return json_ok({"folder": await _shown(request, await _folder(request))})


async def rename_folder(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    _manager(folder, member)
    body = await read_body(request, RENAME_BODY)
    name = body["name"].strip()
    if not name:
        raise ApiError(400, "invalid_name", "Name the folder.")
    updated = await call(ctx, ctx.store.update_folder, folder.id, name=name)
    await call(ctx, folders.audit, ctx, member, "folder.rename", folder, name=name)
    return json_ok({"folder": await _shown(request, updated or folder)})


async def delete_folder(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    _manager(folder, member)
    lease = await call(ctx, ctx.store.runner_lease, folder.lease_id) if folder.lease_id else None
    if lease is not None and lease.live:
        try:
            await leases_of(ctx).end(lease, END_CANCELLED, member)
        except LeaseError as exc:
            raise _from(exc) from None
    await call(ctx, ctx.store.delete_folder, folder.id)
    await call(ctx, folders.audit, ctx, member, "folder.delete", folder, name=folder.name)
    await folders.recheck_attached(ctx, leases_of(ctx), folder)
    return no_content()


async def open_folder(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    await _opener(request, folder, member)
    try:
        folder, _lease = await folders.ensure_lease(ctx, leases_of(ctx), folder, member)
    except (folders.FolderError, LeaseError) as exc:
        raise _from(exc) from None
    return json_ok({"folder": await _shown(request, folder)})


# -- shares --------------------------------------------------------------------------------


async def set_shares(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    _manager(folder, member)
    body = await read_body(request, SHARES_BODY)
    try:
        shares = await call(ctx, folders.resolve_shares, ctx.store, folder, body["shares"])
    except folders.FolderError as exc:
        raise _from(exc) from None
    before = {
        (s.grantee_type, s.grantee) for s in await call(ctx, ctx.store.folder_shares, folder.id)
    }
    await call(ctx, ctx.store.set_folder_shares, folder.id, shares)
    after = set(shares)
    if after and not before:
        await call(ctx, held_sign_ins.stop_held, leases_of(ctx), folder.lease_id)
    for kind, grantee in sorted(after - before):
        await call(
            ctx, folders.audit, ctx, member, "folder.share", folder, type=kind, grantee=grantee
        )
    for kind, grantee in sorted(before - after):
        await call(
            ctx, folders.audit, ctx, member, "folder.unshare", folder, type=kind, grantee=grantee
        )
    await folders.recheck_attached(ctx, leases_of(ctx), folder)
    return json_ok({"folder": await _shown(request, folder)})


# -- sessions ------------------------------------------------------------------------------


async def list_sessions(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    await _opener(request, folder, member)
    page = read_page(request)
    found = await call(ctx, ctx.store.folder_sessions, folder.id, -1)
    shown, next_cursor = paged(
        found, lambda s: (s.last_active_at or 0, s.id), page, descending=True
    )
    views = [await call(ctx, folders.session_view, ctx.store, s) for s in shown]
    return json_ok({"sessions": views, "next_cursor": next_cursor})


async def create_session(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    await _opener(request, folder, member)
    body = await read_body(request, SESSION_BODY)
    if folder.kind == KIND_SESSION:
        raise ApiError(409, "one_session", "A shared session holds one chat. Open that one.")
    title = str(body.get("title") or "").strip()
    made = await call(
        ctx,
        ctx.store.create_folder_session,
        ids.new_folder_session_id(),
        folder.id,
        title,
        member.id,
    )
    await call(ctx, folders.audit, ctx, member, "folder.session_start", folder, session=made.id)
    return json_ok(
        {"session": await call(ctx, folders.session_view, ctx.store, made)}, created=True
    )


async def rename_session(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    folder = await _folder(request)
    await _opener(request, folder, member)
    session_id = request.match_info["session_id"]
    found = (
        await call(ctx, ctx.store.folder_session, session_id)
        if ids.FOLDER_SESSION_RE.fullmatch(session_id)
        else None
    )
    if found is None or found.folder_id != folder.id:
        raise not_found("session")
    body = await read_body(request, SESSION_BODY)
    if folder.kind == KIND_SESSION:
        raise ApiError(409, "one_session", "Rename the shared session itself.")
    updated = await call(
        ctx, ctx.store.rename_folder_session, found.id, str(body.get("title") or "").strip()
    )
    return json_ok({"session": await call(ctx, folders.session_view, ctx.store, updated or found)})


_PATH = "/folders"
_ONE = _PATH + "/{folder_id}"
_FOLDER_ANSWER = wrap("folder", ref("Folder"))
_SESSION_ANSWER = wrap("session", ref("FolderSession"))

ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_folders,
        "listFolders",
        "The shared folders and shared sessions you own or that are shared with you",
        tag="folders",
        query=PAGE_QUERY,
        response=paged_list_of("folders", "Folder"),
    ),
    Route(
        "POST",
        _PATH,
        create_folder,
        "createFolder",
        "Share a folder, or one session, on a runner pool you may use, and start its lease",
        tag="folders",
        body=CREATE_BODY,
        response=_FOLDER_ANSWER,
        status=201,
    ),
    Route(
        "GET",
        _ONE,
        get_folder,
        "getFolder",
        "One shared folder",
        tag="folders",
        response=_FOLDER_ANSWER,
    ),
    Route(
        "PATCH",
        _ONE,
        rename_folder,
        "renameFolder",
        "Rename a folder (its owner or an admin)",
        tag="folders",
        body=RENAME_BODY,
        response=_FOLDER_ANSWER,
    ),
    Route(
        "DELETE",
        _ONE,
        delete_folder,
        "deleteFolder",
        "Delete a folder and end its lease (its owner or an admin)",
        tag="folders",
        status=204,
    ),
    Route(
        "POST",
        _ONE + "/open",
        open_folder,
        "openFolder",
        "Make sure the folder's lease is on a runner: resumed, or started again",
        tag="folders",
        response=_FOLDER_ANSWER,
    ),
    Route(
        "PUT",
        _ONE + "/shares",
        set_shares,
        "setFolderShares",
        "Replace who the folder is shared with (its owner or an admin)",
        tag="folders",
        body=SHARES_BODY,
        response=_FOLDER_ANSWER,
    ),
    Route(
        "GET",
        _ONE + "/sessions",
        list_sessions,
        "listFolderSessions",
        "The folder's sessions, most recently active first",
        tag="folders",
        query=PAGE_QUERY,
        response=paged_list_of("sessions", "FolderSession"),
    ),
    Route(
        "POST",
        _ONE + "/sessions",
        create_session,
        "createFolderSession",
        "Start a session in the folder; its id is the key every session frame names",
        tag="folders",
        body=SESSION_BODY,
        response=_SESSION_ANSWER,
        status=201,
    ),
    Route(
        "PATCH",
        _ONE + "/sessions/{session_id}",
        rename_session,
        "renameFolderSession",
        "Retitle one of the folder's sessions",
        tag="folders",
        body=SESSION_BODY,
        response=_SESSION_ANSWER,
    ),
]

__all__ = ["ROUTES"]
